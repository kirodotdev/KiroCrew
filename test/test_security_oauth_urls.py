"""Tests for kiro_crew.security: the OAuth authorization-URL credential gate.

Where OAuth entropy is exempt, how ``sanitized_oauth_endpoint`` and its display form name a
rejected endpoint without leaking it, whether the allowlist would fix a rejection, and the
operator's ``oauth_endpoints.json`` extension.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
from collections.abc import Callable
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import unquote

import pytest
from oauth_url_corpus import OPERATOR_EXTENSION_OAUTH_URLS

from kiro_crew import security
from kiro_crew.security import (
    exfil,
    is_sensitive_path,
    oauth_url_contains_credential,
    record_discovered_oauth_endpoint,
    redact_credentials,
    redact_exfiltration_urls,
    sanitized_oauth_endpoint,
    sanitized_oauth_endpoint_display,
    scan_exfiltration_urls,
)
from kiro_crew.testing.synthetic_credentials import SAMPLE_AWS_SECRET, github_classic


def _assert_link_kept_around_the_segment(url: str, head: str, tail: str) -> None:
    """The URL redactor keeps *url* or masks only the segment between *head* and *tail*."""
    cleaned, warnings = redact_exfiltration_urls(url)
    if cleaned == url:
        assert warnings == []
        return
    assert cleaned == f"{head}[REDACTED: encoded credential]{tail}"
    assert warnings


class TestOAuthAuthorizationUrlRedaction:
    """OAuth entropy is exempt only in the dedicated ACP banner-safety path."""

    STATE = "opaque-state-123"
    CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
    BARE_AWS_SECRET = SAMPLE_AWS_SECRET
    BARE_AWS_SECRET_ALNUM = "Qh4Tm2Vx9KpRcxZ8Nw" "3HdyJf1Lb5Gs0Ye9Ua2WkE"
    GITHUB_TOKEN = github_classic(seed=125)
    NOTION_URL = (
        "https://api.notion.com/v1/oauth/authorize"
        "?client_id=client123&response_type=code"
        f"&state={STATE}&code_challenge={CHALLENGE}"
        "&code_challenge_method=S256"
    )

    @staticmethod
    def _assert_general_redactors_remove_secret(url: str, secret: str) -> None:
        text = f"Model output: {url}"
        for redactor in (redact_credentials, redact_exfiltration_urls):
            cleaned, warnings = redactor(text)
            assert secret not in cleaned
            assert warnings

    def test_exact_notion_authorize_url_passes_banner_only(self) -> None:
        assert len(self.CHALLENGE) == 43
        assert oauth_url_contains_credential(self.NOTION_URL) is False

        # The generic URL redactor masks only credential values, and a state and
        # a PKCE challenge are none, so it keeps the link whole.
        assert redact_exfiltration_urls(self.NOTION_URL) == (self.NOTION_URL, [])

    def test_diagnostic_identifies_long_query_parameter_shape(self) -> None:
        opaque_state = "Ab9_" * 64
        url = "https://id.example-idp.com/authorize?state=" + opaque_state

        diagnostic = security.diagnose_oauth_url_credential(url)

        assert diagnostic is not None
        assert diagnostic.rule == "exfil_query_length"
        assert diagnostic.component == "query_parameter"
        assert diagnostic.parameter == "state"
        assert diagnostic.shape.length == len(opaque_state)
        assert diagnostic.shape.ascii_uppercase == 64
        assert diagnostic.shape.ascii_lowercase == 64
        assert diagnostic.shape.digits == 64
        assert diagnostic.shape.symbols == 64

    def test_diagnostic_identifies_nonstandard_param_bare_secret_rule(self) -> None:
        url = self.NOTION_URL + f"&session_blob={self.BARE_AWS_SECRET_ALNUM}"

        diagnostic = security.diagnose_oauth_url_credential(url)

        assert diagnostic is not None
        assert diagnostic.rule == "credential_scan_bare_secret_raw"
        assert diagnostic.component == "query_parameter"
        assert diagnostic.parameter is None
        assert diagnostic.shape.length == len(self.BARE_AWS_SECRET_ALNUM)

    @pytest.mark.parametrize("parameter", ["state", "code_challenge", "client_id"])
    def test_recognized_oauth_entropy_does_not_hit_bare_secret_lottery(
        self, parameter: str
    ) -> None:
        digest = hashlib.sha256(b"synthetic-oauth-entropy-regression").digest()
        if parameter == "state":
            entropy = base64.b64encode(digest).decode()[:40]
            url = self.NOTION_URL.replace(self.STATE, entropy, 1)
        else:
            entropy = base64.urlsafe_b64encode(digest).decode().rstrip("=")
            target = self.CHALLENGE if parameter == "code_challenge" else "client123"
            url = self.NOTION_URL.replace(target, entropy, 1)

        # The fixed digest is deliberately one whose shape reaches the generic
        # bare-secret heuristic. OAuth entropy at an approved endpoint must not
        # inherit that probabilistic verdict.
        assert security._text_contains_bare_secret(entropy)
        assert security.diagnose_oauth_url_credential(url) is None
        assert oauth_url_contains_credential(url) is False

    def test_40_character_client_id_keeps_bare_secret_scan(self) -> None:
        client_id = self.BARE_AWS_SECRET_ALNUM
        url = self.NOTION_URL.replace("client123", client_id, 1)

        assert len(client_id) == 40
        assert client_id.isalnum()
        assert security._text_contains_bare_secret(client_id)
        assert oauth_url_contains_credential(url) is True

    @pytest.mark.parametrize("symbol", [".", "_", "-", "~"])
    @pytest.mark.parametrize("placement", ["prepended", "appended"])
    def test_padded_40_character_client_id_keeps_bare_secret_scan(
        self, symbol: str, placement: str
    ) -> None:
        secret = self.BARE_AWS_SECRET_ALNUM
        client_id = symbol + secret if placement == "prepended" else secret + symbol
        url = self.NOTION_URL.replace("client123", client_id, 1)

        assert len(client_id) == 41
        assert security._text_contains_bare_secret(client_id)
        assert oauth_url_contains_credential(url) is True

    @pytest.mark.parametrize(
        "body_length",
        [69, 101],
        ids=["below-minimum", "above-maximum"],
    )
    def test_secret_wrapped_in_nonmatching_salesforce_length_keeps_scan(
        self, body_length: int
    ) -> None:
        secret = self.BARE_AWS_SECRET_ALNUM
        client_id = "3MVG9" + secret + "A" * (body_length - len(secret))
        url = self.NOTION_URL.replace("client123", client_id, 1)

        assert len(client_id.removeprefix("3MVG9")) == body_length
        assert security._text_contains_bare_secret(client_id)
        assert oauth_url_contains_credential(url) is True

    def test_benign_nonmatching_client_id_passes_without_exemption(self) -> None:
        client_id = "ordinary-client-id"
        url = self.NOTION_URL.replace("client123", client_id, 1)

        assert security._oauth_entropy_value_is_protocol_shaped("client_id", client_id) is False
        assert security._text_contains_bare_secret(client_id) is False
        assert oauth_url_contains_credential(url) is False

    @pytest.mark.parametrize(
        "parameter", ["redirect_uri", "scope", "response_type", "code_challenge_method"]
    )
    def test_non_entropy_oauth_parameter_keeps_markerless_secret_scan(self, parameter: str) -> None:
        secret = self.BARE_AWS_SECRET_ALNUM
        url = self.NOTION_URL + f"&{parameter}={secret}"

        assert len(secret) == 40
        assert security._text_contains_bare_secret(secret)
        assert oauth_url_contains_credential(url) is True

    def test_unknown_parameter_keeps_markerless_secret_scan(self) -> None:
        """An unknown parameter (not in the rule table's identifier set) keeps
        the markerless bare-secret heuristic even at an approved endpoint."""
        secret = self.BARE_AWS_SECRET_ALNUM
        url = self.NOTION_URL + f"&session_blob={secret}"

        assert len(secret) == 40
        assert security._text_contains_bare_secret(secret)
        assert oauth_url_contains_credential(url) is True

    @pytest.mark.parametrize(
        ("label", "mutate"),
        [
            ("standard-alphabet", lambda value: value[:41] + "+/"),
            ("percent-encoded-slash", lambda value: value[:40] + "%2F" + value[40:42]),
        ],
    )
    def test_client_id_exemption_rejects_nonmatching_characters(
        self, label: str, mutate: Callable[[str], str]
    ) -> None:
        """Client ids outside the 43-char base64url and Salesforce shapes reject."""
        digest = hashlib.sha256(b"synthetic-oauth-entropy-regression").digest()
        value = mutate(base64.urlsafe_b64encode(digest).decode().rstrip("="))
        url = self.NOTION_URL.replace("client123", value, 1)

        assert security._text_contains_bare_secret(unquote(value)), label
        assert oauth_url_contains_credential(url) is True

    def test_client_id_exemption_needs_an_approved_endpoint(self) -> None:
        digest = hashlib.sha256(b"synthetic-oauth-entropy-regression").digest()
        value = base64.urlsafe_b64encode(digest).decode().rstrip("=")
        url = self.NOTION_URL.replace("client123", value, 1).replace(
            "api.notion.com", "auth.attacker.example", 1
        )

        assert oauth_url_contains_credential(url) is True

    @pytest.mark.parametrize(
        "client_id",
        [
            "3MVG9." + BARE_AWS_SECRET_ALNUM + "." + "A" * 28,
            "3MVG9_" + BARE_AWS_SECRET_ALNUM + "_" + "A" * 28,
            "3MVG9.." + BARE_AWS_SECRET_ALNUM + "." + "A" * 27,
            "3MVG9." + "A" * 28 + "." + BARE_AWS_SECRET_ALNUM,
            "3MVG9.." + BARE_AWS_SECRET_ALNUM + ".." + "A" * 26,
        ],
        ids=[
            "gpt-dot-case",
            "underscore-separators",
            "first-piece-after-prefix",
            "last-piece",
            "between-empty-pieces",
        ],
    )
    def test_salesforce_shape_with_bare_secret_piece_is_rejected(self, client_id: str) -> None:
        url = self.NOTION_URL.replace("client123", client_id, 1)

        assert 70 <= len(client_id.removeprefix("3MVG9")) <= 100
        assert security._text_contains_bare_secret(client_id)
        assert oauth_url_contains_credential(url) is True

    # A real-shape consumer key whose `.`-separated piece after `vS.` is 42
    # letters and digits.
    SALESFORCE_KEY_WITH_LONG_PIECE = (
        "3MVG9d8"
        "..zR7ygAq"
        "EfBzSFn1"
        "PGuFNLKm"
        "0YBpQZK1"
        "vS.abCdE"
        "xYz12345"
        "67890AbC"
        "dEfGhIjK"
        "lMnOpQrS"
        "tUvWx"
    )
    # A real-shape consumer key with no separator and no 40-character window
    # the bare-secret scan flags.
    SALESFORCE_KEY_DOT_FREE = (
        "3MVG9A2kN3Bn17hswqtzLD8pYc5QmT0LgX4Je9Rt"
        "U7bNrkfmqdZ7sK1DfGhJ3MnB6yTcR2Vw8PxvzhtqF8L2Q5mN9T"
    )

    def test_salesforce_key_with_long_piece_is_rejected_at_builtin_endpoint(self) -> None:
        # Only endpoints listed in oauth_endpoints.json accept the Salesforce
        # shape unscanned; at a builtin endpoint client_id keeps the full scan.
        consumer_key = self.SALESFORCE_KEY_WITH_LONG_PIECE
        url = self.NOTION_URL.replace("client123", consumer_key, 1)

        assert len(consumer_key) == 85
        assert max(len(piece) for piece in consumer_key.split(".")) == 42
        assert security._oauth_entropy_value_is_protocol_shaped("client_id", consumer_key) is False
        assert oauth_url_contains_credential(url) is True

    def test_dot_free_salesforce_key_passes_the_scan_at_builtin_endpoint(self) -> None:
        """A consumer key the bare-secret scan does not flag passes, as on main."""
        consumer_key = self.SALESFORCE_KEY_DOT_FREE
        url = self.NOTION_URL.replace("client123", consumer_key, 1)

        assert 70 <= len(consumer_key.removeprefix("3MVG9")) <= 100
        assert consumer_key.isalnum()
        assert security._text_contains_bare_secret(consumer_key) is False
        assert oauth_url_contains_credential(url) is False

    def test_salesforce_shape_with_glued_secret_is_rejected(self) -> None:
        client_id = "3MVG9" + self.BARE_AWS_SECRET_ALNUM + "A" * 30
        url = self.NOTION_URL.replace("client123", client_id, 1)

        assert len(client_id.removeprefix("3MVG9")) == 70
        assert security._text_contains_bare_secret(client_id)
        assert oauth_url_contains_credential(url) is True

    def _url_at_mcp_discovered_endpoint(self, consumer_key: str) -> bool:
        host = "login.salesforce.com"
        path = "/services/oauth2/authorize"
        mcp_url = "https://mcp.salesforce.example/auth"
        try:
            assert record_discovered_oauth_endpoint(host, path, mcp_url=mcp_url, server_name="mcp")
            url = f"https://{host}{path}?client_id={consumer_key}&response_type=code"
            return oauth_url_contains_credential(url, "mcp")
        finally:
            exfil._OAUTH_DISCOVERED_ENDPOINTS.clear()

    def test_dot_free_salesforce_key_passes_at_mcp_discovered_endpoint(self) -> None:
        """A consumer key the bare-secret scan does not flag passes, as on main."""
        assert self._url_at_mcp_discovered_endpoint(self.SALESFORCE_KEY_DOT_FREE) is False

    def test_salesforce_key_with_long_piece_is_rejected_at_mcp_discovered_endpoint(self) -> None:
        # A discovered endpoint is not operator-listed, so client_id keeps the full scan.
        consumer_key = self.SALESFORCE_KEY_WITH_LONG_PIECE
        assert len(consumer_key) == 85
        assert self._url_at_mcp_discovered_endpoint(consumer_key) is True

    @pytest.mark.parametrize("filler", [30, 50], ids=["first-in-body", "longest-body"])
    def test_salesforce_shape_with_bare_secret_is_rejected_at_mcp_discovered_endpoint(
        self, filler: int
    ) -> None:
        client_id = "3MVG9" + self.BARE_AWS_SECRET_ALNUM + "A" * filler
        assert 70 <= len(client_id.removeprefix("3MVG9")) <= 100
        assert self._url_at_mcp_discovered_endpoint(client_id) is True

    def test_salesforce_consumer_key_rejected_at_unapproved_host(self) -> None:
        """Salesforce consumer keys are rejected at unapproved hosts."""
        consumer_key = (
            "3MVG9d8"
            "..zR7ygAq"
            "EfBzSFn1"
            "PGuFNLKm"
            "0YBpQZK1"
            "vS.abCdE"
            "xYz12345"
            "67890AbC"
            "dEfGhIjK"
            "lMnOpQrS"
            "tUvWx"
        )
        assert len(consumer_key) == 85
        url = (
            f"https://auth.attacker.example/oauth/authorize"
            f"?client_id={consumer_key}&response_type=code"
        )

        assert oauth_url_contains_credential(url) is True

    def test_entropy_exemption_does_not_cover_adversarial_url_shapes(self) -> None:
        digest = hashlib.sha256(b"synthetic-oauth-entropy-regression").digest()
        entropy = base64.b64encode(digest).decode()[:40]
        approved = self.NOTION_URL.replace(self.STATE, entropy, 1)
        adversarial_urls = {
            "http": approved.replace("https://", "http://", 1),
            "explicit-port": approved.replace("api.notion.com", "api.notion.com:443", 1),
            "host-suffix": approved.replace("api.notion.com", "api.notion.com.attacker.example", 1),
            "path-suffix": approved.replace("/v1/oauth/authorize", "/v1/oauth/authorize/extra", 1),
            "userinfo": self.NOTION_URL.replace("https://", f"https://{entropy}@", 1),
            "path": self.NOTION_URL.replace(
                "/v1/oauth/authorize", f"/v1/oauth/{entropy}/authorize", 1
            ),
            "path-params": self.NOTION_URL.replace(
                "/v1/oauth/authorize", "/v1/oauth/authorize;session=ok", 1
            ),
            "fragment": self.NOTION_URL + f"#{entropy}",
            "backslash": rf"https://evil.example\@api.notion.com/v1/oauth/authorize?state={entropy}",
            "unknown-param": self.NOTION_URL + f"&session_blob={entropy}",
        }

        for shape, url in adversarial_urls.items():
            assert security.diagnose_oauth_url_credential(url) is not None, shape
            assert oauth_url_contains_credential(url) is True, shape

    def test_credential_shaped_parameter_name_is_omitted(self) -> None:
        raw_name = self.GITHUB_TOKEN
        url = f"https://api.notion.com/v1/oauth/authorize?{raw_name}=x"

        diagnostic = security.diagnose_oauth_url_credential(url)

        assert diagnostic is not None
        assert diagnostic.parameter is None
        assert raw_name not in json.dumps(diagnostic.as_dict(), sort_keys=True)

    def test_unrecognized_parameter_name_is_omitted_from_diagnostic_and_log(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        raw_name = "opaqueCredentialLikeKey"
        opaque_value = "Ab9_" * 64
        url = f"https://id.example-idp.com/authorize?{raw_name}={opaque_value}"

        diagnostic = security.diagnose_oauth_url_credential(url)

        assert diagnostic is not None
        assert diagnostic.rule == "exfil_query_length"
        assert diagnostic.parameter is None
        with caplog.at_level("WARNING", logger="kiro_crew.security"):
            assert oauth_url_contains_credential(url) is True
        output = json.dumps(diagnostic.as_dict(), sort_keys=True) + "\n" + caplog.text
        assert raw_name not in output
        assert opaque_value not in output

    def test_diagnostic_and_log_never_disclose_parameter_value(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        raw_value = self.GITHUB_TOKEN
        url = self.NOTION_URL.replace(self.STATE, raw_value, 1)

        diagnostic = security.diagnose_oauth_url_credential(url)
        assert diagnostic is not None
        assert diagnostic.rule == "fixed_credential_raw"
        assert diagnostic.component == "query_parameter"
        assert diagnostic.parameter == "state"

        with caplog.at_level("WARNING", logger="kiro_crew.security"):
            assert oauth_url_contains_credential(url) is True

        serialized = json.dumps(diagnostic.as_dict(), sort_keys=True)
        logged = "\n".join(record.getMessage() for record in caplog.records)
        digest = hashlib.sha256(raw_value.encode()).hexdigest()
        for output in (serialized, repr(diagnostic), logged):
            assert url not in output
            assert raw_value not in output
            assert raw_value[:16] not in output
            assert raw_value[-16:] not in output
            assert digest not in output

    @pytest.mark.parametrize(
        "url",
        [
            NOTION_URL.replace("api.notion.com", "evil.example", 1),
            NOTION_URL.replace("api.notion.com", "api.notion.com.evil.example", 1),
            NOTION_URL.replace("/v1/oauth/authorize", "/v1/oauth/authorize/extra", 1),
            NOTION_URL.replace("api.notion.com", "api.notion.com:443", 1),
            NOTION_URL.replace("https://", "http://", 1),
        ],
        ids=[
            "unapproved-host",
            "suffix-host",
            "path-prefix",
            "explicit-port",
            "http-scheme",
        ],
    )
    def test_unapproved_endpoint_fails_closed(self, url: str) -> None:
        assert oauth_url_contains_credential(url) is True

    def test_userinfo_embedded_token_fails_closed(self) -> None:
        url = f"https://{self.GITHUB_TOKEN}@api.notion.com/v1/oauth/authorize" "?state=ok"
        assert oauth_url_contains_credential(url) is True
        cleaned, warnings = redact_credentials(url)
        assert self.GITHUB_TOKEN not in cleaned
        assert warnings

    def test_backslash_authority_spoof_fails_closed(self) -> None:
        url = r"https://evil.com\@api.notion.com/v1/oauth/authorize?state=ok"
        assert oauth_url_contains_credential(url) is True

    def test_bare_aws_secret_in_hostname_fails_closed(self) -> None:
        assert len(self.BARE_AWS_SECRET_ALNUM) == 40
        url = f"https://{self.BARE_AWS_SECRET_ALNUM}.example/oauth/authorize" "?state=ok"
        assert oauth_url_contains_credential(url) is True

    def test_bare_aws_secret_in_fragment_fails_closed(self) -> None:
        assert len(self.BARE_AWS_SECRET) == 40
        url = f"{self.NOTION_URL}#{self.BARE_AWS_SECRET}"
        assert oauth_url_contains_credential(url) is True

    @pytest.mark.parametrize(
        "suffix",
        [
            ";session=ok?state=ok",
            "?state=ok#continue",
        ],
        ids=["path-params", "fragment"],
    )
    def test_path_params_and_fragments_fail_closed(self, suffix: str) -> None:
        url = "https://api.notion.com/v1/oauth/authorize" + suffix
        assert oauth_url_contains_credential(url) is True

    def test_unknown_query_parameter_with_secret_fails_closed(self) -> None:
        url = self.NOTION_URL + f"&session_blob={self.GITHUB_TOKEN}"
        assert oauth_url_contains_credential(url) is True
        self._assert_general_redactors_remove_secret(url, self.GITHUB_TOKEN)

    def test_off_length_challenge_loses_the_s256_exemption(self) -> None:
        # An S256 challenge is base64url of a 32-byte digest: exactly 43 chars.
        # A 40-char value in that field is not a challenge shape.
        assert len(self.BARE_AWS_SECRET_ALNUM) == 40
        url = self.NOTION_URL.replace(self.CHALLENGE, self.BARE_AWS_SECRET_ALNUM, 1)
        assert oauth_url_contains_credential(url) is True

    def test_duplicate_value_in_standard_and_unknown_param_fails_closed(self) -> None:
        url = self.NOTION_URL + f"&session_blob={self.CHALLENGE}"
        assert oauth_url_contains_credential(url) is True
        # The challenge is a public value, so the general redactor keeps the link;
        # the gate above is what refuses it.
        assert redact_exfiltration_urls(url) == (url, [])

    @pytest.mark.parametrize("parameter", ["state", "code_challenge"])
    @pytest.mark.parametrize(
        "credential",
        [
            "AKIA" "IOSFODNN7EXAMPLE",
            GITHUB_TOKEN,
        ],
        ids=["aws-access-key", "github-token"],
    )
    def test_fixed_credential_inside_recognized_param_fails_closed(
        self, parameter: str, credential: str
    ) -> None:
        original = self.STATE if parameter == "state" else self.CHALLENGE
        url = self.NOTION_URL.replace(original, f"prefix{credential}suffix", 1)
        assert oauth_url_contains_credential(url) is True
        if credential.startswith("AKIA"):
            # An AWS key ID is an identifier, so the general redactors keep the link;
            # the gate above is what refuses it.
            text = f"Model output: {url}"
            for redactor in (redact_credentials, redact_exfiltration_urls):
                assert redactor(text)[0] == text
            return
        self._assert_general_redactors_remove_secret(url, credential)

    def test_once_percent_decoded_fixed_credential_fails_closed(self) -> None:
        encoded_token = "%67%68%70%5F" + self.GITHUB_TOKEN.removeprefix("ghp_")
        url = self.NOTION_URL.replace(self.STATE, encoded_token, 1)
        assert oauth_url_contains_credential(url) is True

    def test_base64_encoded_credential_inside_state_fails_closed(self) -> None:
        encoded = base64.b64encode(self.GITHUB_TOKEN.encode()).decode()
        url = self.NOTION_URL.replace(self.STATE, encoded, 1)
        assert oauth_url_contains_credential(url) is True
        self._assert_general_redactors_remove_secret(url, encoded)

    def test_bare_aws_secret_inside_state_fails_closed_everywhere(self) -> None:
        assert len(self.BARE_AWS_SECRET) == 40
        # A base64-standard-alphabet run is a shape base64url cannot emit, so it
        # never inherits the entropy exemption -- no `+`/`/` reaches the blanked
        # set at an approved endpoint.
        assert "/" in self.BARE_AWS_SECRET
        url = self.NOTION_URL.replace(self.STATE, self.BARE_AWS_SECRET, 1)
        assert oauth_url_contains_credential(url) is True
        # The general redactors keep a bare 40-character run with no key ID nearby
        # and no label; the gate above is what refuses the link.
        text = f"Model output: {url}"
        for redactor in (redact_credentials, redact_exfiltration_urls):
            assert redactor(text)[0] == text

    def test_percent_encoded_secret_alphabet_cannot_buy_the_exemption(self) -> None:
        # The markerless scan runs on the raw and decoded URL, so the shape test
        # must too: `%2F` must not launder a base64-standard run into exemption.
        url = self.NOTION_URL.replace(self.STATE, self.BARE_AWS_SECRET.replace("/", "%2F"), 1)
        assert oauth_url_contains_credential(url) is True

    @pytest.mark.parametrize(
        "encoded_slash",
        ["%2F", "%252F", "%25252F", "%2525252F"],
        ids=["single", "double", "triple", "over-budget"],
    )
    def test_no_encoding_depth_earns_the_entropy_exemption(self, encoded_slash: str) -> None:
        # One decode pass is not enough to JUDGE the shape: `%252F` decodes to
        # `%2F`, which still carries no literal `/`, so a raw-plus-one-decode test
        # would hand the exemption to a base64-standard run. Every decoded form
        # must keep the shape, and a value still decodable at the bound fails
        # closed.
        #
        # Scoped to the exemption predicate on purpose. Whether the banner then
        # WARNS on a doubly-encoded run is a separate, pre-existing property of
        # the markerless scan, which decodes the URL twice while
        # `_MAX_URL_DECODE_PASSES` is 3 -- so `%252F` goes unflagged even in a
        # parameter that was never exempt and at an unapproved endpoint. This
        # test must not claim to cover that gap.
        value = self.BARE_AWS_SECRET.replace("/", encoded_slash)
        assert security._oauth_entropy_value_is_protocol_shaped("state", value) is False

    @pytest.mark.parametrize("parameter", ["state", "code_challenge"])
    def test_markerless_secret_shape_is_banner_exempt_and_generically_kept(
        self, parameter: str
    ) -> None:
        if parameter == "state":
            value = self.BARE_AWS_SECRET_ALNUM
            original = self.STATE
        else:
            value = self.BARE_AWS_SECRET_ALNUM + "abc"
            original = self.CHALLENGE
        url = self.NOTION_URL.replace(original, value, 1)

        # A markerless value that IS base64url-shaped (and, for the challenge,
        # the right length) is indistinguishable from normal OAuth entropy at
        # this approved parameter boundary. The general output redactors have no
        # shape heuristic at all: a bare run with no label stays with them too.
        assert oauth_url_contains_credential(url) is False
        text = f"Model output: {url}"
        for redactor in (redact_credentials, redact_exfiltration_urls):
            assert redactor(text)[0] == text

    def test_bare_aws_secret_in_path_without_query_fails_closed(self) -> None:
        url = f"https://attacker.example/-{self.BARE_AWS_SECRET}"
        assert "?" not in url
        assert oauth_url_contains_credential(url) is True

    @pytest.mark.parametrize(
        "encoded_header",
        [
            "-----BEGIN+RSA+" "PRIVATE+KEY-----",
            "-----%42%45%47%49%4E%20RSA%20PRIVATE%20KEY-----",
        ],
        ids=["form-encoded-spaces", "percent-encoded-header"],
    )
    def test_encoded_pem_header_in_path_fails_closed_everywhere(self, encoded_header: str) -> None:
        url = f"https://attacker.example/upload/{encoded_header}/c2hvcnQ"
        assert oauth_url_contains_credential(url) is True

        assert scan_exfiltration_urls(url)
        # The gate and the scan are what refuse it. The redactor may mask the
        # header it decodes, as it does in plain text, but never the whole link.
        _assert_link_kept_around_the_segment(url, "https://attacker.example/upload/", "/c2hvcnQ")

    def test_multiply_percent_encoded_credential_in_path_fails_closed(
        self,
    ) -> None:
        """A single decode pass leaves a double-encoded payload intact
        ("%2542" -> "%42" -> "B"), so the scan decodes until stable."""
        from urllib.parse import quote

        once = quote("-----BEGIN RSA " "PRIVATE KEY-----", safe="-")
        for encoded in (once, quote(once, safe="-"), quote(quote(once, safe="-"), safe="-")):
            url = f"https://attacker.example/upload/{encoded}/x"
            assert oauth_url_contains_credential(url) is True
            assert scan_exfiltration_urls(url)
            # The redactor may mask the header it decodes, but never the whole link.
            _assert_link_kept_around_the_segment(url, "https://attacker.example/upload/", "/x")

    def test_credential_surviving_the_decode_budget_fails_closed(self) -> None:
        """A payload still decodable when the decode budget runs out is refused.

        The decode loop is bounded so a deliberately over-encoded URL cannot
        spin it. That bound must not be an escape hatch: a credential wrapped in
        more layers than the budget allows was never seen in plaintext, and the
        intermediate forms defeat both remaining checks -- the fixed-credential
        patterns match literal markers, not percent text, and the heavy-encoding
        detector needs 20+ CONSECUTIVE octets, which short escapes like "%2520"
        never form. Saturation is now treated as credential-bearing rather than
        clean, so the bound costs precision and never soundness.

        Parameterized on the budget on purpose: raising the cap is not a fix,
        and this must keep failing closed at whatever the cap becomes.
        """
        from urllib.parse import quote

        from kiro_crew.security import _MAX_URL_DECODE_PASSES

        encoded = quote("-----BEGIN RSA " "PRIVATE KEY-----", safe="-")
        for _ in range(_MAX_URL_DECODE_PASSES):
            encoded = quote(encoded, safe="-")
        url = f"https://attacker.example/upload/{encoded}/x"

        assert scan_exfiltration_urls(url)
        # No credential value in it, so the redactor keeps the link.
        assert redact_exfiltration_urls(url) == (url, [])

    def test_a_benign_singly_encoded_url_is_left_alone(self) -> None:
        """The saturation guard must not redact ordinary encoded URLs.

        One decode pass reaches a stable payload here, so the budget is never
        exhausted and the guard stays silent. This is the positive control for
        the test above: a fail-closed rule that fires on normal traffic would
        be indistinguishable from over-redaction.
        """
        url = "https://docs.example.com/guide?path=%2Fhome%2Fuser%2Freport.pdf"

        assert scan_exfiltration_urls(url) == []
        cleaned, warnings = redact_exfiltration_urls(url)
        assert cleaned == url
        assert warnings == []

    def test_heavy_percent_encoding_in_standard_param_fails_closed(self) -> None:
        url = self.NOTION_URL.replace(self.STATE, "%41" * 25, 1)
        assert oauth_url_contains_credential(url) is True
        # No credential value in it, so the general redactor keeps the link.
        assert redact_exfiltration_urls(url) == (url, [])

    def test_miro_mcp_authorize_endpoint_is_approved(self) -> None:
        """mcp.miro.com/authorize is a reporter-verified RFC 8414 endpoint
        -- a real PKCE consent URL there must pass the banner gate."""
        url = self.NOTION_URL.replace(
            "https://api.notion.com/v1/oauth/authorize",
            "https://mcp.miro.com/authorize",
            1,
        )
        assert oauth_url_contains_credential(url) is False


class TestSanitizedOAuthEndpoint:
    """``sanitized_oauth_endpoint`` names a rejected endpoint without leaking.

    The boolean gate alone leaves the user unable to tell WHICH URL tripped the
    scanner; this helper surfaces host+path only. The invariant under
    test: query values, fragments, userinfo, and credential-bearing paths never
    appear in the returned tuple.
    """

    GITHUB_TOKEN = "ghp_" "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef12"

    def test_returns_host_and_path_only(self) -> None:
        result = sanitized_oauth_endpoint(
            "https://idp.example/realms/dev/authorize"
            "?state=topsecretstate&code_challenge=alsosecret"
        )
        assert result == ("idp.example", "/realms/dev/authorize")

    def test_query_values_never_echoed(self) -> None:
        result = sanitized_oauth_endpoint(
            f"https://idp.example/authorize?token={self.GITHUB_TOKEN}"
        )
        assert result is not None
        assert self.GITHUB_TOKEN not in "".join(result)

    def test_host_is_lowercased(self) -> None:
        assert sanitized_oauth_endpoint("https://IdP.Example/Authorize") == (
            "idp.example",
            "/Authorize",  # paths are case-sensitive, only the host normalizes
        )

    def test_empty_path_defaults_to_root(self) -> None:
        assert sanitized_oauth_endpoint("https://idp.example") == ("idp.example", "/")

    def test_userinfo_authority_returns_none(self) -> None:
        """A userinfo-bearing authority is never named — raw or percent-encoded
        (user%3Apass%40host hides inside what urlparse reports as the
        hostname), mirroring the rejection gate's own check."""
        assert (
            sanitized_oauth_endpoint(f"https://{self.GITHUB_TOKEN}@idp.example/authorize") is None
        )
        assert (
            sanitized_oauth_endpoint("https://user%3Apass%40idp.example/authorize?state=x") is None
        )
        # DOUBLE-encoded userinfo (%2540) survives one decode pass; the "@"
        # check runs at every decode layer like the rest of the scan.
        assert (
            sanitized_oauth_endpoint("https://user%253Apass%2540idp.example/authorize?state=x")
            is None
        )

    def test_fragment_never_echoed(self) -> None:
        result = sanitized_oauth_endpoint("https://idp.example/authorize#fragmentsecret")
        assert result == ("idp.example", "/authorize")

    def test_credential_in_path_is_redacted(self) -> None:
        result = sanitized_oauth_endpoint(f"https://idp.example/{self.GITHUB_TOKEN}/authorize")
        assert result is not None
        host, path = result
        assert host == "idp.example"
        assert self.GITHUB_TOKEN not in path
        assert path == security.REDACTED_CREDENTIAL_TAG

    def test_format_character_split_credential_in_path_is_redacted(self) -> None:
        """Invisible format characters (U+200B) split a credential so no
        substring pattern matches, yet the browser renders the fragments
        visually reassembled — presence of ANY category-Cf character in a
        component is disqualifying on its own."""
        split_token = "\u200b".join(
            self.GITHUB_TOKEN[i : i + 8] for i in range(0, len(self.GITHUB_TOKEN), 8)
        )
        result = sanitized_oauth_endpoint(f"https://idp.example/{split_token}/authorize?x=1")
        assert result is not None
        host, path = result
        assert host == "idp.example"
        assert "\u200b" not in path
        assert path == security.REDACTED_CREDENTIAL_TAG

    def test_percent_encoded_format_character_in_path_is_redacted(self) -> None:
        """%E2%80%8B only becomes U+200B after a decode pass — the format
        character check runs on every decode layer like the rest of the scan."""
        encoded_zwsp = "%E2%80%8B"
        result = sanitized_oauth_endpoint(f"https://idp.example/auth{encoded_zwsp}orize?state=x")
        assert result is not None
        host, path = result
        assert host == "idp.example"
        assert path == security.REDACTED_CREDENTIAL_TAG

    def test_format_character_in_host_returns_none(self) -> None:
        """A host carrying an invisible format character is not a nameable
        identity — the helper falls back to the unnamed message."""
        assert sanitized_oauth_endpoint("https://idp\u200bevil.example/authorize") is None

    def test_percent_encoded_credential_in_path_is_redacted(self) -> None:
        encoded = "%67%68%70%5F" + self.GITHUB_TOKEN.removeprefix("ghp_")
        result = sanitized_oauth_endpoint(f"https://idp.example/{encoded}/authorize")
        assert result is not None
        host, path = result
        assert self.GITHUB_TOKEN not in path
        assert encoded not in path
        assert path == security.REDACTED_CREDENTIAL_TAG

    def test_double_percent_encoded_credential_in_path_is_redacted(self) -> None:
        """The rejection gate decodes up to _MAX_URL_DECODE_PASSES, so it
        rejects a DOUBLE-encoded credential on a deeper pass — the sanitizer
        must not echo bytes the gate refused."""
        double_encoded = "%2567%2568%2570%255F" + self.GITHUB_TOKEN.removeprefix("ghp_")
        result = sanitized_oauth_endpoint(f"https://idp.example/{double_encoded}/authorize")
        assert result is not None
        _, path = result
        assert self.GITHUB_TOKEN not in path
        assert double_encoded not in path
        assert path == security.REDACTED_CREDENTIAL_TAG

    def test_path_still_decodable_past_budget_is_redacted(self) -> None:
        """A path that keeps yielding new decode layers past the budget cannot
        be fully scanned — fail closed to the tag, mirroring the gate."""
        nested = "%2525252541"  # "A" percent-encoded 5 layers deep
        result = sanitized_oauth_endpoint(f"https://idp.example/{nested}/authorize")
        assert result is not None
        _, path = result
        assert path == security.REDACTED_CREDENTIAL_TAG

    def test_plus_delimited_private_key_in_path_is_redacted(self) -> None:
        """Form-encoded material delimits with "+"; the scan must fold it to
        spaces (unquote_plus) or a plus-separated private-key header slips
        through every decode layer unmatched."""
        result = sanitized_oauth_endpoint("https://idp.example/BEGIN+RSA+PRIVATE+KEY/authorize")
        assert result is not None
        _, path = result
        assert path == security.REDACTED_CREDENTIAL_TAG

    def test_credential_in_hostname_returns_none(self) -> None:
        """A credential smuggled into a DNS label (hyphens are DNS-legal, so a
        Slack-token-shaped label parses as a hostname) must not be echoed —
        a host is an identity, so the whole helper bails."""
        url = "https://xoxb-1234567890-AbCdEfGhIjKl.evil.example/authorize?state=x"
        assert sanitized_oauth_endpoint(url) is None

    def test_non_ascii_host_is_surfaced_as_idna_alabel(self) -> None:
        """An internationalized host surfaces in punycode A-label form: defuses
        homoglyph spoofing and matches the ASCII-only oauth_endpoints.json
        entry shape."""
        result = sanitized_oauth_endpoint("https://bücher.example/authorize")
        assert result is not None
        host, path = result
        assert host == "xn--bcher-kva.example"
        assert host.isascii()
        assert path == "/authorize"

    def test_fullwidth_host_normalizing_into_a_credential_returns_none(self) -> None:
        """IDNA nameprep folds fullwidth characters to ASCII, so a token-shaped
        fullwidth host can NORMALIZE INTO a credential the pre-IDNA scan could
        not match — the surfaced form must be re-scanned after every transform."""
        fullwidth = "ｘｏｘｂ－１２３４５６７８９０－ａｂｃｄｅｆｇｈｉｊｋｌ"
        assert sanitized_oauth_endpoint(f"https://{fullwidth}.evil.example/authorize") is None

    def test_overlong_path_is_truncated(self) -> None:
        # Hyphenated segments: no 40+ run of the base64 alphabet, so the path
        # is benign-long rather than entropy-suspicious — it truncates, not
        # redacts.
        long_path = "/seg-ment" * 40
        result = sanitized_oauth_endpoint(f"https://idp.example{long_path}")
        assert result is not None
        _, path = result
        assert len(path) == security._SANITIZED_OAUTH_PATH_MAX_LEN + 1
        assert path.endswith("…")

    def test_overlong_host_is_capped_with_a_marker(self) -> None:
        # 30-char labels: below the 40-char bare-run floor, so the host is
        # benign-long — it caps, not bails, and the cap is VISIBLE: a chopped
        # host that reads as a whole hostname names an endpoint that does not
        # exist, which is worse than an obviously partial one.
        long_host = ".".join(["a" * 30] * 9) + ".example"
        result = sanitized_oauth_endpoint(f"https://{long_host}/authorize")
        assert result is not None
        host, _ = result
        assert len(host) == security._SANITIZED_OAUTH_HOST_MAX_LEN + 1
        assert host.endswith("…")
        assert host[:-1] == long_host[: security._SANITIZED_OAUTH_HOST_MAX_LEN]

    def test_a_host_at_the_cap_is_not_marked(self) -> None:
        # Exactly the DNS maximum is a legal hostname; only an EXCESS is chopped.
        # 30-char labels again: no 40-char run that reads as a bare secret.
        at_cap = ".".join(["b" * 30] * 8) + ".abcde"
        assert len(at_cap) == security._SANITIZED_OAUTH_HOST_MAX_LEN
        result = sanitized_oauth_endpoint(f"https://{at_cap}/authorize")
        assert result == (at_cap, "/authorize")

    @pytest.mark.parametrize(
        "url",
        [
            "",
            "https://[bad-ipv6/x",
            "not a url at all",
            "https:///path-without-host",
        ],
        ids=["empty", "invalid-ipv6", "not-a-url", "no-host"],
    )
    def test_unparseable_urls_return_none(self, url: str) -> None:
        assert sanitized_oauth_endpoint(url) is None


def _long_state_query(*, extra: str = "") -> str:
    """A standard front-channel query whose opaque ``state`` pushes it past the
    long-query heuristic: rejected at any endpoint outside the allowlist, clean
    at an allowlisted one, because every parameter is a known OAuth name."""
    return (
        "?client_id=client123&response_type=code"
        "&redirect_uri=https%3A%2F%2Fexample.com%2Fcallback"
        "&code_challenge=E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
        "&code_challenge_method=S256"
        "&state=" + ("a1B2c3D4" * 16) + extra
    )


class TestOAuthRejectionIsEndpointExemptible:
    """``oauth_rejection_is_endpoint_exemptible`` answers "would the allowlist fix it?".

    The counterfactual (``diagnose_oauth_url_credential(url,
    assume_approved_endpoint=True)``) re-runs the real gate with the endpoint
    treated as approved and nothing else relaxed. The operator-extension corpus
    is the positive set by definition: each entry is a URL the field rejected
    until its operator added the endpoint.
    """

    @pytest.mark.parametrize(
        ("url", "endpoint"),
        [(url, endpoint) for _, url, endpoint in OPERATOR_EXTENSION_OAUTH_URLS],
        ids=[name for name, _, _ in OPERATOR_EXTENSION_OAUTH_URLS],
    )
    def test_corpus_urls_are_rejected_today_and_pass_once_allowlisted(
        self, url: str, endpoint: tuple[str, str]
    ) -> None:
        assert security.diagnose_oauth_url_credential(url) is not None
        assert security.diagnose_oauth_url_credential(url, assume_approved_endpoint=True) is None
        assert security.oauth_rejection_is_endpoint_exemptible(url) is True

    @pytest.mark.parametrize(
        "url",
        [
            "https://idp.example.com/authorize?access_token=AKIAIOSFODNN7EXAMPLE",
            "https://idp.example.com/authorize" + _long_state_query(extra="#frag"),
            "https://idp.example.com/authorize;v=1" + _long_state_query(),
            f"https://user:pw@idp.example.com/authorize{_long_state_query()}",
            "http://idp.example.com/authorize" + _long_state_query(),
            "https://idp.example.com:8443/authorize" + _long_state_query(),
            "https://idp.example.com/authorize?state=" + ("%41" * 80),
        ],
        ids=[
            "fixed-credential-in-query",
            "fragment",
            "path-params",
            "userinfo",
            "http-scheme",
            "explicit-port",
            "heavy-percent-encoding",
        ],
    )
    def test_unconditional_rules_still_reject_under_the_assumption(self, url: str) -> None:
        assert security.diagnose_oauth_url_credential(url) is not None
        assert (
            security.diagnose_oauth_url_credential(url, assume_approved_endpoint=True) is not None
        )
        assert security.oauth_rejection_is_endpoint_exemptible(url) is False

    def test_a_url_the_gate_accepts_has_nothing_to_exempt(self) -> None:
        clean = "https://idp.example.com/authorize?state=abc&code_challenge_method=S256"
        assert security.diagnose_oauth_url_credential(clean) is None
        assert security.oauth_rejection_is_endpoint_exemptible(clean) is False

    def test_the_assumption_does_not_consult_the_operator_file(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The counterfactual is a pure re-run of the gate: no allowlist lookup,
        so no ``oauth_endpoint_extension_used`` audit event can fire for an
        endpoint nobody actually approved."""
        looked_up: list[tuple[str, str]] = []

        def spy(host: str, path: str, server_name: str | None = None) -> bool:
            looked_up.append((host, path))
            return False

        monkeypatch.setattr(security, "_approved_oauth_authorization_endpoint", spy)
        url = OPERATOR_EXTENSION_OAUTH_URLS[0][1]
        assert security.diagnose_oauth_url_credential(url, assume_approved_endpoint=True) is None
        assert looked_up == []
        assert security.diagnose_oauth_url_credential(url) is not None
        assert looked_up != []

    def test_the_default_verdict_is_unchanged(self) -> None:
        """``assume_approved_endpoint`` defaults off, so the boolean gate every
        caller uses is byte-for-byte the old one."""
        url = OPERATOR_EXTENSION_OAUTH_URLS[0][1]
        assert security.oauth_url_contains_credential(url) is True


class TestSanitizedOAuthEndpointDisplay:
    """``sanitized_oauth_endpoint_display`` is the COPY-READY contract.

    The diagnostic pair may legitimately carry a component that is not
    pasteable (redaction tag, ``…`` cap) or that the ``oauth_endpoints.json``
    loader would refuse (``localhost``, an IP literal, a percent-escape in the
    path); and a URL may be rejected for a reason the allowlist cannot clear
    (a fixed credential, a fragment, path parameters, ``http``, a port). A card
    that says "add THIS to oauth_endpoints.json" must hand back a string only
    when adding it would actually work. Every signature the helper judges is
    enumerated here with its verdict, so a widened or narrowed rule shows up as
    a specific row rather than a vague failure.
    """

    GITHUB_TOKEN = "ghp_" "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef12"
    Q = _long_state_query()

    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            ("https://idp.example.com/authorize" + Q, "idp.example.com/authorize"),
            (
                "https://IdP.Example.COM/Realms/Dev/Authorize" + Q,
                "idp.example.com/Realms/Dev/Authorize",
            ),
            ("https://idp.example.com" + Q, "idp.example.com/"),
            ("https://bücher.example/authorize" + Q, "xn--bcher-kva.example/authorize"),
            # Operator-extension shapes the loader exists for: an Okta org, an
            # Auth0 tenant, a Keycloak realm, a tenant-scoped Entra path.
            (
                "https://dev-123456.okta.com/oauth2/default/v1/authorize" + Q,
                "dev-123456.okta.com/oauth2/default/v1/authorize",
            ),
            ("https://acme.us.auth0.com/authorize" + Q, "acme.us.auth0.com/authorize"),
            (
                "https://idp.example.com/realms/dev/protocol/openid-connect/auth" + Q,
                "idp.example.com/realms/dev/protocol/openid-connect/auth",
            ),
            (
                "https://login.microsoftonline.com/tenant-id/oauth2/v2.0/authorize" + Q,
                "login.microsoftonline.com/tenant-id/oauth2/v2.0/authorize",
            ),
        ],
        ids=[
            "long-state-query-dropped",
            "host-lowercased-path-case-kept",
            "empty-path-becomes-slash",
            "idn-host-in-a-label-form",
            "okta-org",
            "auth0-tenant",
            "keycloak-realm",
            "entra-tenant-path",
        ],
    )
    def test_nameable_endpoints_come_back_as_host_slash_path(self, url: str, expected: str) -> None:
        assert sanitized_oauth_endpoint_display(url) == expected

    @pytest.mark.parametrize(
        ("name", "url", "endpoint"),
        OPERATOR_EXTENSION_OAUTH_URLS,
        ids=[name for name, _, _ in OPERATOR_EXTENSION_OAUTH_URLS],
    )
    def test_the_operator_extension_corpus_is_named_verbatim(
        self, name: str, url: str, endpoint: tuple[str, str]
    ) -> None:
        """The URLs the extension file exists for are exactly the ones the card
        must name, and the string it names is the entry that fixes them."""
        host, path = endpoint
        assert sanitized_oauth_endpoint_display(url) == f"{host}{path}"

    @pytest.mark.parametrize(
        "url",
        [
            # -- the diagnostic pair itself is None --
            "",
            "not a url at all",
            "https:///path-without-host",
            f"https://{GITHUB_TOKEN}@idp.example.com/authorize" + Q,
            "https://user%3Apass%40idp.example.com/authorize" + Q,
            "https://AKIAIOSFODNN7EXAMPLE.example.com/authorize" + Q,
            # -- pair is not pasteable: redaction tag / cap marker --
            "https://idp.example.com/AKIAIOSFODNN7EXAMPLE/authorize" + Q,
            "https://idp.example.com" + "/seg-ment" * 40 + Q,
            "https://" + ".".join(["a" * 30] * 9) + ".example/authorize" + Q,
            # -- the extension loader would refuse the host --
            "https://localhost/authorize" + Q,
            "https://10.0.0.1/authorize" + Q,
            "https://idp.example.com./authorize" + Q,
            "https://idp/authorize" + Q,
            # -- the extension loader would refuse the path --
            "https://idp.example.com/auth%20orize" + Q,
            "https://idp.example.com/../authorize" + Q,
            "https://idp.example.com/auth\\orize" + Q,
            # -- the allowlist could not clear the rejection --
            "https://idp.example.com/authorize?access_token=AKIAIOSFODNN7EXAMPLE",
            "https://idp.example.com/authorize" + _long_state_query(extra="#frag"),
            "https://idp.example.com/authorize;v=1" + Q,
            "http://idp.example.com/authorize" + Q,
            "https://idp.example.com:8443/authorize" + Q,
            "https://idp.example.com:443/authorize" + Q,
            # -- not rejected at all: nothing to name --
            "https://idp.example.com/authorize?state=x&code_challenge_method=S256",
        ],
        ids=[
            "empty",
            "not-a-url",
            "no-host",
            "userinfo",
            "encoded-userinfo",
            "credential-in-host",
            "credential-in-path-redacted",
            "overlong-path-capped",
            "overlong-host-capped",
            "localhost-no-letter-tld",
            "ipv4-literal",
            "trailing-dot-host",
            "single-label-host",
            "percent-escape-in-path",
            "dot-dot-in-path",
            "backslash-in-path",
            "fixed-credential-in-query",
            "fragment",
            "path-params",
            "http-scheme",
            "explicit-port",
            "explicit-default-port",
            "accepted-url",
        ],
    )
    def test_unnameable_endpoints_return_none(self, url: str) -> None:
        assert sanitized_oauth_endpoint_display(url) is None

    def test_the_display_string_is_exactly_what_the_loader_would_accept(self) -> None:
        """Contract closure: split the string back into (host, path) and run it
        through the SAME validators the extension loader applies, so the two
        can only drift together."""
        display = sanitized_oauth_endpoint_display(
            "https://idp.example.com/realms/dev/protocol/openid-connect/auth" + self.Q
        )
        assert display is not None
        host, _, rest = display.partition("/")
        path = "/" + rest
        assert security._OAUTH_EXTENSION_HOST_RE.fullmatch(host)
        assert security._valid_oauth_extension_path(path)
        assert security._validate_operator_oauth_entries(
            {"additional_authorization_endpoints": [{"host": host, "path": path}]}
        ) == frozenset({(host, path)})

    def test_the_raw_url_and_its_query_never_appear_in_the_display(self) -> None:
        url = "https://idp.example.com/authorize" + self.Q
        display = sanitized_oauth_endpoint_display(url)
        assert display == "idp.example.com/authorize"
        for secret in ("a1B2c3D4", "E9Melhoa2Owv", "client_id", "?", "https://"):
            assert secret not in display

    def test_a_redacted_path_is_refused_rather_than_joined(self) -> None:
        # The diagnostic pair is (host, tag): the tag must never be glued onto
        # the host as if it were a path a user could type.
        url = "https://idp.example.com/AKIAIOSFODNN7EXAMPLE/authorize" + self.Q
        assert sanitized_oauth_endpoint(url) == (
            "idp.example.com",
            security._REDACTED_CREDENTIAL_TAG,
        )
        assert sanitized_oauth_endpoint_display(url) is None


class TestOperatorOAuthEndpointExtension:
    """The keystone ``oauth_endpoints.json`` extends the OAuth endpoint set.

    The builtin ``_OAUTH_AUTHORIZATION_ENDPOINTS`` is deliberately code-owned;
    the operator's extension file is the only way to widen it, it fails soft to
    EMPTY on any defect, and every entry is strictly validated. HTTPS-only /
    no-explicit-port / exact-match semantics are identical to the builtin set
    and not relaxable via the file.
    """

    HOST = "acme.okta.com"
    PATH = "/oauth2/v1/authorize"
    CONSENT_URL = (
        "https://acme.okta.com/oauth2/v1/authorize"
        "?client_id=0oabcde12345FGHIJ697"
        "&response_type=code"
        "&scope=openid%20profile%20email%20offline_access"
        "&redirect_uri=https%3A%2F%2Fexample.com%2Fcallback"
        "&code_challenge=E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
        "&code_challenge_method=S256"
        "&state=" + ("Zx9yW8vU" * 12)
    )

    @staticmethod
    def _write_extension(home: Path, entries: object) -> None:
        (home / "oauth_endpoints.json").write_text(
            (
                json.dumps({"additional_authorization_endpoints": entries})
                if not isinstance(entries, str)
                else entries
            ),
            encoding="utf-8",
        )

    @pytest.fixture(autouse=True)
    def _isolated_extension_state(
        self, _floor_monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> Path:
        """Fresh home + fresh process-global audit/memo state for EVERY test.

        The dedupe set and the file memo are process-global by design; without
        a reset, tests exercising the real emit path would depend on execution
        order.
        """
        from kiro_crew import security

        _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        _floor_monkeypatch.setattr(security, "_OAUTH_EXTENSION_AUDITED", set())
        _floor_monkeypatch.setattr(security, "_OAUTH_EXTENSION_MEMO", {})
        return tmp_path

    @pytest.fixture()
    def ext_home(self, _isolated_extension_state: Path) -> Path:
        return _isolated_extension_state

    # ── Loader: fail-soft postures ──

    def test_missing_file_yields_empty_set(self, ext_home: Path) -> None:
        from kiro_crew.security import _load_operator_oauth_endpoints

        assert _load_operator_oauth_endpoints() == frozenset()

    @pytest.mark.parametrize(
        "content",
        ["{not json", "[]", '"just a string"', '{"additional_authorization_endpoints": {}}'],
        ids=["corrupt", "non-object", "string", "key-not-list"],
    )
    def test_defective_file_yields_empty_set(self, ext_home: Path, content: str) -> None:
        from kiro_crew.security import _load_operator_oauth_endpoints

        self._write_extension(ext_home, content)
        assert _load_operator_oauth_endpoints() == frozenset()

    @pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
    def test_utf8_bom_file_lists_its_entry(self, ext_home: Path, newline: str) -> None:
        """A Windows editor's UTF-8 BOM save is read like a plain UTF-8 file."""
        from kiro_crew.security import _load_operator_oauth_endpoints
        from kiro_crew.security.exfil import _operator_listed_oauth_endpoint

        doc = json.dumps(
            {"additional_authorization_endpoints": [{"host": self.HOST, "path": self.PATH}]},
            indent=2,
        ).replace("\n", newline)
        (ext_home / "oauth_endpoints.json").write_bytes(b"\xef\xbb\xbf" + doc.encode("utf-8"))
        assert _load_operator_oauth_endpoints() == frozenset({(self.HOST, self.PATH)})
        assert _operator_listed_oauth_endpoint(self.HOST, self.PATH) is True

    def test_utf16_file_is_skipped_with_one_warning(
        self, ext_home: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """A UTF-16 save lists nothing and says why, once per file version."""
        from kiro_crew.security import _load_operator_oauth_endpoints

        doc = json.dumps(
            {"additional_authorization_endpoints": [{"host": self.HOST, "path": self.PATH}]}
        )
        (ext_home / "oauth_endpoints.json").write_bytes(doc.encode("utf-16"))
        with caplog.at_level(logging.DEBUG, logger="kiro_crew.security"):
            assert _load_operator_oauth_endpoints() == frozenset()
            assert _load_operator_oauth_endpoints() == frozenset()
        warnings = [
            r
            for r in caplog.records
            if r.name == "kiro_crew.security.exfil" and r.levelno == logging.WARNING
        ]
        assert len(warnings) == 1
        assert "oauth_endpoints.json" in warnings[0].getMessage()
        assert "UTF-16" in warnings[0].getMessage()

    def test_a_file_nested_past_the_parser_limit_yields_nothing(
        self, ext_home: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """``json.loads`` raises RecursionError, not ValueError, for deep nesting."""
        from kiro_crew.security import _load_operator_oauth_endpoints

        self._write_extension(ext_home, "[" * 100_000 + "]" * 100_000)
        with caplog.at_level(logging.WARNING, logger="kiro_crew.security"):
            assert _load_operator_oauth_endpoints() == frozenset()
        assert [r.levelno for r in caplog.records if r.name == "kiro_crew.security.exfil"] == [
            logging.WARNING
        ]

    def test_corrupt_file_warns_once_and_absent_file_logs_nothing(
        self, ext_home: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        from kiro_crew.security import _load_operator_oauth_endpoints

        with caplog.at_level(logging.DEBUG, logger="kiro_crew.security"):
            assert _load_operator_oauth_endpoints() == frozenset()
            assert [r for r in caplog.records if r.name == "kiro_crew.security.exfil"] == []
            self._write_extension(ext_home, "{not json")
            assert _load_operator_oauth_endpoints() == frozenset()
            assert _load_operator_oauth_endpoints() == frozenset()
        warnings = [
            r
            for r in caplog.records
            if r.name == "kiro_crew.security.exfil" and r.levelno == logging.WARNING
        ]
        assert len(warnings) == 1
        assert "oauth_endpoints.json" in warnings[0].getMessage()
        assert "{not json" not in warnings[0].getMessage()

    def test_valid_entry_accepted_and_host_lowercased(self, ext_home: Path) -> None:
        from kiro_crew.security import _load_operator_oauth_endpoints

        self._write_extension(ext_home, [{"host": "ACME.Okta.com", "path": self.PATH}])
        assert _load_operator_oauth_endpoints() == frozenset({(self.HOST, self.PATH)})

    def test_hand_edit_takes_effect_without_restart(self, ext_home: Path) -> None:
        """The check-time re-read contract: no gateway restart, no stale memo."""
        from kiro_crew.security import _load_operator_oauth_endpoints

        self._write_extension(ext_home, [{"host": self.HOST, "path": self.PATH}])
        assert _load_operator_oauth_endpoints() == frozenset({(self.HOST, self.PATH)})
        # Consult the memoized path once more before the edit.
        assert _load_operator_oauth_endpoints() == frozenset({(self.HOST, self.PATH)})

        self._write_extension(ext_home, [{"host": "other.idp.example", "path": "/authorize"}])
        # Force a distinct mtime even on filesystems with coarse timestamps.
        os.utime(
            ext_home / "oauth_endpoints.json",
            ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000),
        )
        assert _load_operator_oauth_endpoints() == frozenset({("other.idp.example", "/authorize")})

        (ext_home / "oauth_endpoints.json").unlink()
        assert _load_operator_oauth_endpoints() == frozenset()

    # ── Loader: hostile entries are individually SKIPPED ──

    @pytest.mark.parametrize(
        "host",
        [
            "*.okta.com",
            "https://acme.okta.com",
            "acme.okta.com:443",
            "user@acme.okta.com",
            "acme.%6fkta.com",
            "acme .okta.com",
            "acme.okta.com\t",
            "acme\\okta.com",
            ".acme.okta.com",
            "acme.okta.com.",
            "192.168.1.1",
            "[::1]",
            "nodots",
            "acme.okta.123",
            "",
            "a" * 260 + ".com",
        ],
        ids=[
            "wildcard",
            "scheme-prefix",
            "explicit-port",
            "userinfo",
            "percent-escape",
            "whitespace",
            "trailing-tab",
            "backslash",
            "leading-dot",
            "trailing-dot",
            "ipv4-literal",
            "ipv6-literal",
            "no-dot",
            "digit-tld",
            "empty",
            "over-length",
        ],
    )
    def test_hostile_host_skipped(self, ext_home: Path, host: str) -> None:
        from kiro_crew.security import _load_operator_oauth_endpoints

        self._write_extension(ext_home, [{"host": host, "path": self.PATH}])
        assert _load_operator_oauth_endpoints() == frozenset()

    @pytest.mark.parametrize(
        "path",
        [
            "authorize",
            "/authorize?x=1",
            "/authorize#frag",
            "/authorize;p=1",
            "/autho%72ize",
            "/auth orize",
            "/auth\\orize",
            "/../authorize",
            "/" + "x" * 513,
        ],
        ids=[
            "no-leading-slash",
            "query",
            "fragment",
            "path-param",
            "percent-escape",
            "whitespace",
            "backslash",
            "dotdot",
            "over-length",
        ],
    )
    def test_hostile_path_skipped(self, ext_home: Path, path: str) -> None:
        from kiro_crew.security import _load_operator_oauth_endpoints

        self._write_extension(ext_home, [{"host": self.HOST, "path": path}])
        assert _load_operator_oauth_endpoints() == frozenset()

    @pytest.mark.parametrize(
        "entry",
        [
            "not-a-dict",
            {"host": 1, "path": "/a"},
            {"host": "ok.example.com", "path": None},
            {"host": "ok.example.com"},
            {},
        ],
        ids=["string-entry", "int-host", "none-path", "missing-path", "empty-dict"],
    )
    def test_non_string_entry_skipped(self, ext_home: Path, entry: object) -> None:
        from kiro_crew.security import _load_operator_oauth_endpoints

        self._write_extension(ext_home, [entry])
        assert _load_operator_oauth_endpoints() == frozenset()

    def test_one_bad_entry_does_not_poison_the_rest(self, ext_home: Path) -> None:
        from kiro_crew.security import _load_operator_oauth_endpoints

        self._write_extension(
            ext_home,
            [{"host": "*.evil.example", "path": "/a"}, {"host": self.HOST, "path": self.PATH}],
        )
        assert _load_operator_oauth_endpoints() == frozenset({(self.HOST, self.PATH)})

    def test_entry_cap_bounds_both_acceptance_and_iteration(self, ext_home: Path) -> None:
        from kiro_crew.security import (
            _ENDPOINT_EXTENSION_CAP,
            _load_operator_oauth_endpoints,
        )

        # Over-cap valid entries: only the first CAP are accepted. A valid
        # entry placed BEYOND the cap must be ignored even when earlier slots
        # were wasted on invalid entries — the slice bounds the iteration
        # itself, so a mangled file cannot amplify into an unbounded walk.
        entries: list[dict] = [
            {"host": f"idp{i}.example.com", "path": "/authorize"}
            for i in range(_ENDPOINT_EXTENSION_CAP + 10)
        ]
        self._write_extension(ext_home, entries)
        assert len(_load_operator_oauth_endpoints()) == _ENDPOINT_EXTENSION_CAP

        invalid_padding: list[dict] = [
            {"host": "*.invalid.example", "path": "/a"}
        ] * _ENDPOINT_EXTENSION_CAP
        self._write_extension(ext_home, invalid_padding + [{"host": self.HOST, "path": self.PATH}])
        assert _load_operator_oauth_endpoints() == frozenset()

    # ── Gate: the extension widens exactly the builtin exemption, nothing more ──

    @staticmethod
    def _salesforce_consumer_key() -> str:
        """An ~85-char Connected App consumer key with bounded pieces."""
        raw = b"".join(
            hashlib.sha256(f"synthetic-salesforce-consumer-key-{i}".encode()).digest()
            for i in range(3)
        )
        body = base64.b64encode(raw).decode().replace("+", ".").replace("/", ".")[:80]
        return "3MVG9" + body[:24] + "." + body[25:49] + "." + body[50:]

    @pytest.mark.parametrize(
        "host",
        ["acme.my.salesforce.com", "acme--dev.sandbox.my.salesforce.com"],
        ids=["my-domain", "sandbox-my-domain"],
    )
    def test_salesforce_authorize_url_passes_once_its_endpoint_is_allowlisted(
        self, ext_home: Path, host: str
    ) -> None:
        """A Salesforce MCP sign-in URL, as a Connected App sends it, passes
        once the operator lists its My Domain endpoint in oauth_endpoints.json.

        The Salesforce consumer-key shape in client_id is not scanned at an
        endpoint the operator listed.
        """
        path = "/services/oauth2/authorize"
        consumer_key = self._salesforce_consumer_key()
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(b"synthetic-salesforce-verifier").digest())
            .decode()
            .rstrip("=")
        )
        state = (
            base64.urlsafe_b64encode(hashlib.sha256(b"synthetic-salesforce-state").digest())
            .decode()
            .rstrip("=")
        )
        url = (
            f"https://{host}{path}"
            "?response_type=code"
            f"&client_id={consumer_key}"
            "&redirect_uri=http%3A%2F%2Flocalhost%3A3334%2Foauth%2Fcallback"
            "&scope=api%20refresh_token%20offline_access"
            f"&code_challenge={challenge}"
            "&code_challenge_method=S256"
            f"&state={state}"
        )
        assert len(consumer_key) == 85
        assert security._text_contains_bare_secret(consumer_key) is False

        # Not on any list: still fails closed.
        assert oauth_url_contains_credential(url) is True
        # The operator's remedy for this host: it now passes.
        self._write_extension(ext_home, [{"host": host, "path": path}])
        assert oauth_url_contains_credential(url) is False
        # A credential in another parameter at the same listed endpoint still rejects.
        leaked = url + "&session_blob=" + ("AKIA" "IOSFODNN7EXAMPLE")
        assert oauth_url_contains_credential(leaked) is True

    # A dynamically registered client_id the bare-secret scan flags: 40 letters
    # and digits.
    DCR_CLIENT_ID = TestOAuthAuthorizationUrlRedaction.BARE_AWS_SECRET_ALNUM
    DCR_HOST = "auth.example.com"
    DCR_PATH = "/oauth"

    def _dcr_url(self, client_id: str) -> str:
        return f"https://{self.DCR_HOST}{self.DCR_PATH}?client_id={client_id}&response_type=code"

    def test_40_character_client_id_passes_at_operator_listed_endpoint(
        self, ext_home: Path
    ) -> None:
        url = self._dcr_url(self.DCR_CLIENT_ID)
        assert len(self.DCR_CLIENT_ID) == 40
        assert security._text_contains_bare_secret(self.DCR_CLIENT_ID)

        assert oauth_url_contains_credential(url) is True
        # The rejection names the operator file as the remedy...
        assert security.oauth_rejection_is_endpoint_exemptible(url, operator_listed=True)
        # ...and listing the endpoint clears it.
        self._write_extension(ext_home, [{"host": self.DCR_HOST, "path": self.DCR_PATH}])
        assert oauth_url_contains_credential(url) is False

    def test_40_character_client_id_rejected_where_endpoint_is_not_listed(
        self, ext_home: Path
    ) -> None:
        self._write_extension(ext_home, [{"host": self.DCR_HOST, "path": "/other"}])
        assert oauth_url_contains_credential(self._dcr_url(self.DCR_CLIENT_ID)) is True
        # A discovered (not operator-listed) endpoint keeps the full scan too.
        try:
            assert record_discovered_oauth_endpoint(
                self.DCR_HOST,
                self.DCR_PATH,
                mcp_url="https://mcp.example.com/mcp",
                server_name="mcp",
            )
            assert oauth_url_contains_credential(self._dcr_url(self.DCR_CLIENT_ID), "mcp") is True
        finally:
            exfil._OAUTH_DISCOVERED_ENDPOINTS.clear()

    def test_40_character_client_id_passes_at_listed_builtin_endpoint(self, ext_home: Path) -> None:
        """Listing a builtin endpoint clears the rejection the remedy text names."""
        host, path = "mcp.notion.com", "/authorize"
        url = f"https://{host}{path}?client_id={self.DCR_CLIENT_ID}&response_type=code"
        assert oauth_url_contains_credential(url) is True
        self._write_extension(ext_home, [{"host": host, "path": path}])
        assert oauth_url_contains_credential(url) is False

    @pytest.mark.parametrize(
        "client_id",
        [
            "AKIA" "IOSFODNN7EXAMPLE",
            "%41KIA" "IOSFODNN7EXAMPLE",
            "Bearer%20" + TestOAuthAuthorizationUrlRedaction.BARE_AWS_SECRET_ALNUM,
            "Bearer+" + TestOAuthAuthorizationUrlRedaction.BARE_AWS_SECRET_ALNUM,
            TestOAuthAuthorizationUrlRedaction.GITHUB_TOKEN,
        ],
        ids=["aws-key-id", "aws-key-id-encoded", "bearer", "bearer-plus", "github-token"],
    )
    def test_credential_client_id_rejected_at_operator_listed_endpoint(
        self, ext_home: Path, client_id: str
    ) -> None:
        self._write_extension(ext_home, [{"host": self.DCR_HOST, "path": self.DCR_PATH}])
        assert oauth_url_contains_credential(self._dcr_url(client_id)) is True

    @pytest.mark.parametrize(
        "client_id",
        [
            "wJalrXUtnFEMI%2FK7MDENG%2FbPxRfiCYEXAMPLEKEY",
            "wJalrXUtnFEMI%2BK7MDENG%2BbPxRfiCYEXAMPLEKEY",
            "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
            "%77" + TestOAuthAuthorizationUrlRedaction.BARE_AWS_SECRET_ALNUM[1:],
            "%2577" + TestOAuthAuthorizationUrlRedaction.BARE_AWS_SECRET_ALNUM[1:],
            TestOAuthAuthorizationUrlRedaction.BARE_AWS_SECRET_ALNUM + "~",
            TestOAuthAuthorizationUrlRedaction.BARE_AWS_SECRET_ALNUM + "A" * 89,
        ],
        ids=[
            "encoded-slash",
            "encoded-plus",
            "raw-slash",
            "encoded-letter",
            "double-encoded-letter",
            "tilde",
            "129-characters",
        ],
    )
    def test_client_id_outside_token_safe_shape_is_scanned_at_listed_endpoint(
        self, ext_home: Path, client_id: str
    ) -> None:
        self._write_extension(ext_home, [{"host": self.DCR_HOST, "path": self.DCR_PATH}])
        assert exfil._operator_client_id_shaped(client_id) is False
        assert oauth_url_contains_credential(self._dcr_url(client_id)) is True

    def test_double_encoded_client_id_is_never_blanked_at_listed_endpoint(self) -> None:
        # The operator shape never blanks a still-encoded value, so the scan
        # judges it as at any approved endpoint.
        value = "wJalrXUtnFEMI%252FK7MDENG%252FbPxRfiCYEXAMPLEKEY"
        url = self._dcr_url(value)
        target = security._oauth_credential_scan_target(
            url, url.split("?", 1)[1], approved_endpoint=True, operator_listed=True
        )
        assert f"client_id={value}" in target

    def test_second_client_id_is_scanned_when_the_first_is_token_safe(self, ext_home: Path) -> None:
        self._write_extension(ext_home, [{"host": self.DCR_HOST, "path": self.DCR_PATH}])
        url = self._dcr_url("abcdefghijklmnop1234") + (
            "&client_id=wJalrXUtnFEMI%2FK7MDENG%2FbPxRfiCYEXAMPLEKEY"
        )
        assert oauth_url_contains_credential(url) is True

    # ── Salesforce client ids: accepted unscanned only at operator-listed endpoints ──

    SF_HOST = "acme.my.salesforce.com"
    SF_PATH = "/services/oauth2/authorize"

    def _sf_url(self, query: str) -> str:
        return f"https://{self.SF_HOST}{self.SF_PATH}?response_type=code&{query}"

    def _list_sf_endpoint(self, home: Path) -> None:
        self._write_extension(home, [{"host": self.SF_HOST, "path": self.SF_PATH}])

    def _at_discovered_sf_endpoint(self, query: str) -> bool:
        try:
            assert record_discovered_oauth_endpoint(
                self.SF_HOST,
                self.SF_PATH,
                mcp_url="https://mcp.salesforce.example/auth",
                server_name="mcp",
            )
            return oauth_url_contains_credential(self._sf_url(query), "mcp")
        finally:
            exfil._OAUTH_DISCOVERED_ENDPOINTS.clear()

    def test_salesforce_key_with_long_piece_depends_on_endpoint_origin(
        self, ext_home: Path
    ) -> None:
        """The real-shape key with a 42-character piece passes only where listed."""
        key = TestOAuthAuthorizationUrlRedaction.SALESFORCE_KEY_WITH_LONG_PIECE
        assert max(len(piece) for piece in key.split(".")) == 42
        assert security._text_contains_bare_secret(key)
        query = f"client_id={key}"

        assert oauth_url_contains_credential(self._sf_url(query)) is True
        assert self._at_discovered_sf_endpoint(query) is True
        # Listing the endpoint is the remedy, so the rejection advertises it...
        assert (
            security.oauth_rejection_is_endpoint_exemptible(
                self._sf_url(query), operator_listed=True
            )
            is True
        )
        assert security.sanitized_oauth_endpoint_display(self._sf_url(query)) == (
            f"{self.SF_HOST}{self.SF_PATH}"
        )
        # ...but a discovered (not operator-listed) approval would not clear it.
        assert security.oauth_rejection_is_endpoint_exemptible(self._sf_url(query)) is False
        self._list_sf_endpoint(ext_home)
        assert oauth_url_contains_credential(self._sf_url(query)) is False

    def test_dot_free_salesforce_key_passes_listed_and_discovered(self, ext_home: Path) -> None:
        query = f"client_id={TestOAuthAuthorizationUrlRedaction.SALESFORCE_KEY_DOT_FREE}"
        assert self._at_discovered_sf_endpoint(query) is False
        self._list_sf_endpoint(ext_home)
        assert oauth_url_contains_credential(self._sf_url(query)) is False

    @pytest.mark.parametrize("filler", [30, 60], ids=["shortest-body", "longer-body"])
    def test_listed_endpoint_trusts_the_salesforce_shape_without_scanning_it(
        self, ext_home: Path, filler: int
    ) -> None:
        """An endpoint listed in oauth_endpoints.json is trusted for this shape.

        A client_id of `3MVG9` plus 70 to 100 letters, digits, dots or
        underscores is not scanned there, even when part of it is a 40-character
        run the scan would flag. An MCP-discovered endpoint still scans it.
        """
        secret = TestOAuthAuthorizationUrlRedaction.BARE_AWS_SECRET_ALNUM
        client_id = "3MVG9" + secret + "A" * filler
        assert 70 <= len(client_id.removeprefix("3MVG9")) <= 100
        query = f"client_id={client_id}"

        assert self._at_discovered_sf_endpoint(query) is True
        self._list_sf_endpoint(ext_home)
        assert oauth_url_contains_credential(self._sf_url(query)) is False

    @pytest.mark.parametrize(
        "parameter",
        ["code_challenge", "redirect_uri", "scope", "response_type", "session_blob"],
    )
    def test_salesforce_shape_outside_client_id_is_scanned_at_listed_endpoint(
        self, ext_home: Path, parameter: str
    ) -> None:
        secret = TestOAuthAuthorizationUrlRedaction.BARE_AWS_SECRET_ALNUM
        value = "3MVG9" + secret + "A" * 30
        url = (
            f"https://{self.SF_HOST}{self.SF_PATH}"
            f"?client_id={TestOAuthAuthorizationUrlRedaction.SALESFORCE_KEY_DOT_FREE}"
            f"&{parameter}={value}"
        )
        self._list_sf_endpoint(ext_home)
        assert oauth_url_contains_credential(url) is True

    def test_extended_endpoint_passes_previously_rejected_consent_url(self, ext_home: Path) -> None:
        # Fails closed with no file (the pre-extension behavior) …
        assert oauth_url_contains_credential(self.CONSENT_URL) is True
        # … and passes once the operator allowlists the exact endpoint.
        self._write_extension(ext_home, [{"host": self.HOST, "path": self.PATH}])
        assert oauth_url_contains_credential(self.CONSENT_URL) is False

    @pytest.mark.parametrize(
        "credential",
        ["AKIA" "IOSFODNN7EXAMPLE", "xoxb-1234567890-abcdefghijkl"],
        ids=["aws-access-key", "slack-token"],
    )
    def test_credential_at_extended_endpoint_still_rejected(
        self, ext_home: Path, credential: str
    ) -> None:
        self._write_extension(ext_home, [{"host": self.HOST, "path": self.PATH}])
        url = self.CONSENT_URL.replace("state=", f"state={credential}", 1)
        assert oauth_url_contains_credential(url) is True

    @pytest.mark.parametrize(
        "mutate",
        [
            lambda u: u.replace("https://", "http://", 1),
            lambda u: u.replace("acme.okta.com", "acme.okta.com:443", 1),
            lambda u: u.replace("acme.okta.com", "other.idp.example", 1),
            lambda u: u.replace("acme.okta.com", "acme.okta.com.attacker.example", 1),
            lambda u: u.replace("/oauth2/v1/authorize", "/oauth2/v1/authorize/extra", 1),
        ],
        ids=["http-scheme", "explicit-port", "unknown-host", "lookalike-suffix", "path-suffix"],
    )
    def test_non_matching_urls_still_fail_closed(self, ext_home: Path, mutate) -> None:
        self._write_extension(ext_home, [{"host": self.HOST, "path": self.PATH}])
        assert oauth_url_contains_credential(mutate(self.CONSENT_URL)) is True

    def test_general_redactors_ignore_the_extension(self, ext_home: Path) -> None:
        # The carve-out stays banner-only: the scan keeps the full heuristics even
        # for an operator-approved endpoint. The redactor masks only credential
        # values, and this link holds none.
        self._write_extension(ext_home, [{"host": self.HOST, "path": self.PATH}])
        assert redact_exfiltration_urls(self.CONSENT_URL) == (self.CONSENT_URL, [])
        assert scan_exfiltration_urls(self.CONSENT_URL)

    # ── SEL audit ──

    def test_extension_approval_emits_audit_event(
        self, ext_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew import security

        self._write_extension(ext_home, [{"host": self.HOST, "path": self.PATH}])
        seen: list[tuple[str, str]] = []
        monkeypatch.setattr(
            security,
            "_emit_oauth_extension_used_event",
            lambda host, path: seen.append((host, path)),
        )
        assert oauth_url_contains_credential(self.CONSENT_URL) is False
        assert (self.HOST, self.PATH) in seen

    def test_builtin_approval_does_not_emit_audit_event(
        self, ext_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew import security

        seen: list[tuple[str, str]] = []
        monkeypatch.setattr(
            security,
            "_emit_oauth_extension_used_event",
            lambda host, path: seen.append((host, path)),
        )
        url = (
            "https://github.com/login/oauth/authorize"
            "?client_id=Iv1.a1b2c3d4e5f6g7h8&state=xyz789randomstring"
        )
        assert oauth_url_contains_credential(url) is False
        assert seen == []

    def test_audit_event_deduped_per_endpoint_but_not_across_endpoints(
        self, ext_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew import security
        from kiro_crew.security import exfil

        logged: list = []

        class _RecorderLog:
            def log(self, event: object) -> None:
                logged.append(event)

        monkeypatch.setattr(exfil, "SecurityEventLog", lambda: _RecorderLog())
        security._emit_oauth_extension_used_event(self.HOST, self.PATH)
        security._emit_oauth_extension_used_event(self.HOST, self.PATH)
        assert len(logged) == 1
        event = logged[0]
        assert event.event_type == "oauth_endpoint_extension_used"
        assert event.metadata["host"] == self.HOST
        assert event.metadata["path"] == self.PATH
        assert event.metadata["file"].endswith("oauth_endpoints.json")

        # A second DISTINCT endpoint still emits: dedupe is per (host, path).
        security._emit_oauth_extension_used_event("other.idp.example", "/authorize")
        assert len(logged) == 2

    @pytest.mark.parametrize("endpoint", sorted(security._OAUTH_AUTHORIZATION_ENDPOINTS))
    @pytest.mark.parametrize(
        "client_id,rejected",
        [
            ("client123", False),
            (TestOAuthAuthorizationUrlRedaction.CHALLENGE, False),
            (TestOAuthAuthorizationUrlRedaction.SALESFORCE_KEY_WITH_LONG_PIECE, True),
            (TestOAuthAuthorizationUrlRedaction.BARE_AWS_SECRET_ALNUM, True),
            (TestOAuthAuthorizationUrlRedaction.GITHUB_TOKEN, True),
        ],
        ids=["ordinary", "base64url", "salesforce", "forty-character", "fixed-signature"],
    )
    def test_unlisted_builtin_client_id_keeps_its_verdict(
        self,
        monkeypatch: pytest.MonkeyPatch,
        endpoint: tuple[str, str],
        client_id: str,
        rejected: bool,
    ) -> None:
        host, path = endpoint
        loader = Mock(return_value=frozenset())
        monkeypatch.setattr(exfil, "_load_operator_oauth_endpoints", loader)
        assert (
            oauth_url_contains_credential(f"https://{host}{path}?client_id={client_id}") is rejected
        )
        # Only a token-safe client_id that reaches the scan asks the operator file.
        assert loader.called is (
            exfil._operator_client_id_shaped(client_id)
            and not security._contains_fixed_credential(client_id)
        )

    @pytest.mark.parametrize(
        "query,rejected",
        [
            ("response_type=code", False),
            ("client_id=client123", False),
            ("client_id=wJalrXUtnFEMI%2FK7MDENG%2FbPxRfiCYEXAMPLEKEY", True),
            (f"state={TestOAuthAuthorizationUrlRedaction.SALESFORCE_KEY_WITH_LONG_PIECE}", False),
        ],
        ids=["no-client-id", "short", "not-token-safe", "salesforce-state"],
    )
    def test_discovered_query_without_token_safe_client_id_never_loads_operator_file(
        self, monkeypatch: pytest.MonkeyPatch, query: str, rejected: bool
    ) -> None:
        endpoint = (self.HOST, self.PATH)
        monkeypatch.setattr(
            exfil, "_OAUTH_DISCOVERED_ENDPOINTS", {(*endpoint, "mcp"): float("inf")}
        )
        loader = Mock(return_value=frozenset({endpoint}))
        monkeypatch.setattr(exfil, "_load_operator_oauth_endpoints", loader)
        # Discovery supplies approval, isolating the client_id lookup.
        assert security._approved_oauth_authorization_endpoint(*endpoint, "mcp")
        url = f"https://{self.HOST}{self.PATH}?{query}"
        assert oauth_url_contains_credential(url, "mcp") is rejected
        loader.assert_not_called()

    def test_discovered_operator_endpoint_audits_salesforce_client_id_once(
        self, ext_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        consumer_key = TestOAuthAuthorizationUrlRedaction.SALESFORCE_KEY_WITH_LONG_PIECE
        url = f"https://{self.HOST}{self.PATH}?client_id={consumer_key}&response_type=code"
        self._write_extension(ext_home, [{"host": self.HOST, "path": self.PATH}])
        monkeypatch.setattr(
            exfil, "_OAUTH_DISCOVERED_ENDPOINTS", {(self.HOST, self.PATH, "mcp"): float("inf")}
        )
        logged: list = []

        class _RecorderLog:
            def log(self, event: object) -> None:
                logged.append(event)

        monkeypatch.setattr(exfil, "SecurityEventLog", lambda: _RecorderLog())
        assert security._text_contains_bare_secret(consumer_key)
        assert security._approved_oauth_authorization_endpoint(self.HOST, self.PATH, "mcp")
        assert logged == []
        loader = Mock(wraps=security._load_operator_oauth_endpoints)
        monkeypatch.setattr(exfil, "_load_operator_oauth_endpoints", loader)
        # Neither counterfactual reads or audits the operator file.
        assert (
            security.diagnose_oauth_url_credential(url, assume_approved_endpoint=True) is not None
        )
        assert (
            security.diagnose_oauth_url_credential(
                url, assume_approved_endpoint=True, assume_operator_listed=True
            )
            is None
        )
        assert logged == []
        assert security._OAUTH_EXTENSION_AUDITED == set()
        loader.assert_not_called()

        assert oauth_url_contains_credential(url, "mcp") is False
        loader.assert_called_once_with()
        assert oauth_url_contains_credential(url, "mcp") is False
        assert loader.call_count == 2
        assert len(logged) == 1
        event = logged[0]
        assert event.event_type == "oauth_endpoint_extension_used"
        assert event.metadata["host"] == self.HOST
        assert event.metadata["path"] == self.PATH
        assert event.metadata["file"] == str(ext_home / "oauth_endpoints.json")

    def test_audit_failure_does_not_break_the_approval(
        self, ext_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.security import exfil

        class _BrokenLog:
            def log(self, event: object) -> None:
                raise RuntimeError("SEL unavailable")

        monkeypatch.setattr(exfil, "SecurityEventLog", lambda: _BrokenLog())
        self._write_extension(ext_home, [{"host": self.HOST, "path": self.PATH}])
        assert oauth_url_contains_credential(self.CONSENT_URL) is False

    # ── Keystone fence: the agent cannot widen its own trust boundary ──

    @pytest.mark.parametrize("prefix", [".kiro/crew", ".kirocrew"])
    def test_extension_file_is_sensitive_under_every_home_prefix(self, prefix: str) -> None:
        from kiro_crew.security import is_sensitive_write_path

        assert is_sensitive_path(f"~/{prefix}/oauth_endpoints.json") is True
        # The write gate is a superset of the read gate; assert it directly so
        # the file-edit tool path is pinned too.
        assert is_sensitive_write_path(f"~/{prefix}/oauth_endpoints.json") is True

    # ── Corpus contract: operator-extension URLs ──

    @pytest.mark.parametrize(
        "provider,url,endpoint",
        OPERATOR_EXTENSION_OAUTH_URLS,
        ids=[p for p, _, _ in OPERATOR_EXTENSION_OAUTH_URLS],
    )
    def test_operator_extension_corpus_default_config_rejects(
        self, ext_home: Path, provider: str, url: str, endpoint: tuple[str, str]
    ) -> None:
        # Without the operator file these endpoints are NOT exempt — this is
        # what keeps the list out of LEGIT_OAUTH_URLS.
        assert oauth_url_contains_credential(url) is True

    @pytest.mark.parametrize(
        "provider,url,endpoint",
        OPERATOR_EXTENSION_OAUTH_URLS,
        ids=[p for p, _, _ in OPERATOR_EXTENSION_OAUTH_URLS],
    )
    def test_operator_extension_corpus_passes_with_allowlisted_endpoint(
        self, ext_home: Path, provider: str, url: str, endpoint: tuple[str, str]
    ) -> None:
        host, path = endpoint
        self._write_extension(ext_home, [{"host": host, "path": path}])
        assert oauth_url_contains_credential(url) is False


# Dynatrace's OpenID metadata publishes ``https://sso.dynatrace.com:443/oauth2/authorize``.
# The runtimes that build the consent URL from it (kiro-cli's Rust ``url`` crate, the
# KAS engine's WHATWG ``URL``) serialize a default port away, so the banner sees the
# URL without ``:443``; the exact pair admits that form, and an explicit port, the
# default one included, stays outside the carve-out as for every other endpoint.
_DYNATRACE_QUERY = (
    "?response_type=code&client_id=dt0s02.ABCDEFGH"
    "&redirect_uri=http%3A%2F%2F127.0.0.1%3A48112%2Fcallback"
    "&state=Zx9Qm2LkT7vB4nR8wY1cHf6sJd3pAeUq"
    "&code_challenge=E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
    "&code_challenge_method=S256&scope=mcp-gateway%3Aservers%3Ainvoke+storage%3Alogs%3Aread"
)


def test_the_dynatrace_consent_url_as_minted_passes_the_banner_gate():
    assert not security.oauth_url_contains_credential(
        f"https://sso.dynatrace.com/oauth2/authorize{_DYNATRACE_QUERY}"
    )


@pytest.mark.parametrize(
    "authority",
    [
        "https://sso.dynatrace.com:443",
        "https://sso.dynatrace.com:8443",
        "http://sso.dynatrace.com",
        "https://sso.dynatrace.com.evil.example",
    ],
)
def test_the_dynatrace_pair_admits_only_the_exact_https_origin(authority):
    assert security.oauth_url_contains_credential(f"{authority}/oauth2/authorize{_DYNATRACE_QUERY}")
