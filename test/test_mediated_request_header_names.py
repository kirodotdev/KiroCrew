"""A mediated request keeps a caller header only when its name is an RFC 9110 token.

The forbidden-name test compares the whole name, so ``"host "`` is not ``"host"``
and would reach the wire, where a lenient peer can trim it back into the header the
filter exists to drop.
"""

from __future__ import annotations

import pytest

from kiro_crew.secrets_mediation.dispatch import _filter_caller_headers
from kiro_crew.secrets_mediation.policy import CredentialPlacement

_BEARER = CredentialPlacement(type="bearer")
_NAMED = CredentialPlacement(type="header", header="X-Api-Key")


@pytest.mark.parametrize(
    "name",
    [
        "host ",
        " host",
        "Host ",
        "authorization ",
        "transfer-encoding ",
        "content-length ",
        "connection ",
        "x-api-key ",
        "x-forwarded-for: evil",
        "X Custom",
        "X-Custom(1)",
        "",
    ],
)
def test_a_name_that_is_not_a_token_is_dropped(name: str) -> None:
    assert _filter_caller_headers({name: "v"}, _NAMED) == {}


@pytest.mark.parametrize("name", ["Host\t", "host\x00", "a\r\nb"])
def test_a_name_with_a_control_character_is_still_dropped(name: str) -> None:
    assert _filter_caller_headers({name: "v"}, _BEARER) == {}


@pytest.mark.parametrize(
    "name",
    [
        "host",
        "Host",
        "content-length",
        "connection",
        "transfer-encoding",
        "Authorization",
        "x-api-key",
        "X-API-KEY",
    ],
)
def test_an_exact_forbidden_name_is_still_dropped_silently(name: str) -> None:
    assert _filter_caller_headers({name: "v"}, _NAMED) == {}


def test_ordinary_headers_are_sent_as_written() -> None:
    headers = {
        "X-Custom-Header": "v",
        "X-Api-Version": "2026-01-01",
        "Accept": "application/json",
        "Content-Type": "application/json; charset=utf-8",
        "X_Trace.Id": "abc-123",
        "If-None-Match": '"etag-1"',
        "User-Agent": "kiro-crew test/1.0 (+https://example.com)",
    }
    assert _filter_caller_headers(headers, _BEARER) == headers


def test_a_bad_name_drops_only_that_header() -> None:
    kept = _filter_caller_headers({"host ": "evil.example", "Accept": "text/plain"}, _BEARER)
    assert kept == {"Accept": "text/plain"}


def test_the_credential_header_is_free_for_a_bearer_placement() -> None:
    # Only the placement's own header is forbidden; under a bearer placement the
    # same name is an ordinary header.
    assert _filter_caller_headers({"X-Api-Key": "v"}, _BEARER) == {"X-Api-Key": "v"}
