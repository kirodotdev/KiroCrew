"""Which Authorization header the Bitbucket Cloud pull-request watch sends."""

from __future__ import annotations

import json

import pytest

from kiro_crew.monitoring import bitbucket_pull_request as bitbucket_module
from kiro_crew.monitoring.bitbucket_pull_request import BitbucketPullRequestProvider
from kiro_crew.sel import SecurityEventLog

_BASIC_PAIR = "Basic dXNlckBleGFtcGxlLmNvbTpzZWNyZXQtdG9rZW4="


@pytest.mark.parametrize(
    ("credentials", "authorization"),
    [
        pytest.param(
            {"BITBUCKET_ACCESS_TOKEN": "access-token"}, "Bearer access-token", id="bearer-only"
        ),
        pytest.param(
            {"BITBUCKET_EMAIL": "user@example.com", "BITBUCKET_API_TOKEN": "secret-token"},
            _BASIC_PAIR,
            id="basic-pair-only",
        ),
        pytest.param(
            {
                "BITBUCKET_ACCESS_TOKEN": "access-token",
                "BITBUCKET_EMAIL": "user@example.com",
                "BITBUCKET_API_TOKEN": "secret-token",
            },
            "Bearer access-token",
            id="both-prefers-access-token",
        ),
        pytest.param(
            {"BITBUCKET_ACCESS_TOKEN": "access-token", "BITBUCKET_EMAIL": "user@example.com"},
            "Bearer access-token",
            id="access-token-ignores-half-pair",
        ),
        pytest.param({}, None, id="neither-anonymous"),
        pytest.param({"BITBUCKET_ACCESS_TOKEN": ""}, None, id="empty-access-token-anonymous"),
    ],
)
def test_bitbucket_auth_headers_pick_one_form(monkeypatch, credentials, authorization):
    audits: list[str] = []
    monkeypatch.setattr(
        bitbucket_module, "_audit_bitbucket", lambda outcome, **_kwargs: audits.append(outcome)
    )

    headers = BitbucketPullRequestProvider._auth_headers(credentials)

    assert headers.get("Authorization") == authorization
    assert headers["Accept"] == "application/json"
    assert audits == []


@pytest.mark.parametrize(
    "token", ["sekrit value", "sekrit-value\n", "sekrit-value\r\nX-Evil: 1", "sekr\u00eft"]
)
def test_bitbucket_auth_headers_refuse_malformed_access_token(monkeypatch, tmp_path, token):
    monkeypatch.setattr(SecurityEventLog, "_instance", None)
    audit = SecurityEventLog(base_dir=tmp_path, sync=True)
    monkeypatch.setattr(bitbucket_module, "sel", lambda: audit)

    with pytest.raises(PermissionError, match="malformed") as raised:
        BitbucketPullRequestProvider._auth_headers({"BITBUCKET_ACCESS_TOKEN": token})

    assert token not in str(raised.value)
    events = audit.recent()
    assert [(event["outcome"], event["error"]) for event in events] == [
        ("denied", "credentials_malformed")
    ]
    assert json.dumps(token)[1:-1] not in json.dumps(events)
    assert "sekr" not in str(raised.value) + json.dumps(events)


def test_bitbucket_https_fetch_sends_access_token_as_bearer(monkeypatch):
    sent: list[object] = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, _limit):
            return b'{"values": []}'

    class Opener:
        def open(self, request, *, timeout):
            sent.append(request.get_header("Authorization"))
            return Response()

    monkeypatch.setattr(bitbucket_module, "build_opener", lambda _redirect: Opener())
    monkeypatch.setattr(bitbucket_module, "_audit_bitbucket", lambda *_args, **_kwargs: None)
    target = bitbucket_module.parse_bitbucket_pull_request_target(
        "https://bitbucket.org/acme/widgets/pull-requests/10"
    )

    BitbucketPullRequestProvider._fetch_https(
        target, "comments", {"BITBUCKET_ACCESS_TOKEN": "access-token"}
    )

    assert sent == ["Bearer access-token"]
