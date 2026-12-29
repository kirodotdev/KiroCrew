"""Credit usage read with a ``KIRO_API_KEY`` (``handlers/kiro_usage_api_key.py``).

Run against loopback stand-ins for the two Kiro control-plane hosts, through the
module's real urllib transport: what is sent (``TokenType: API_KEY``, kiro-cli's
origin, no profile ARN), which host is asked next when one refuses, that no
redirect is followed, and that the key reaches no log line.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from kiro_control_plane_fake import USAGE_BODY, control_plane

import kiro_crew.dashboard.handlers.kiro_usage_api as api
import kiro_crew.dashboard.handlers.kiro_usage_api_key as key_api
from kiro_crew.agent_sdk import engine_sign_in

#: Never a real key: a marker the assertions look for in every log line.
_FAKE_KEY = "FAKE-usage-key-0123456789"

_REFUSED_KEY = {"__type": "example.controlplane#AccessDeniedException", "message": "Invalid token"}


@pytest.fixture
def hosts(monkeypatch):
    """Point the usage module's host table at loopback servers: ``use(us, eu)``."""
    monkeypatch.setattr(api, "_API_DEGRADED_WARNED", False)

    def use(us, eu):
        table = {"us-east-1": us.url, "eu-central-1": eu.url, "eu-west-1": eu.url}
        monkeypatch.setattr(api, "_USAGE_ENDPOINTS", table)

    return use


def test_the_request_is_the_one_kiro_cli_sends_for_a_key(hosts):
    with control_plane() as us, control_plane() as eu:
        hosts(us, eu)
        result = key_api.fetch_usage_limits_with_api_key(_FAKE_KEY)
    assert result.auth_state == api.AUTH_OK
    assert result.usage["credits_used"] == 120.5 and result.usage["credits_plan"] == 1000.0
    assert result.usage["email"] == "seat-owner@example.com"
    (sent,) = us.requests
    assert sent["target"].endswith(".GetUsageLimits")
    assert sent["headers"]["tokentype"] == "API_KEY"
    assert sent["headers"]["authorization"] == f"Bearer {_FAKE_KEY}"
    # A key's profile is the service's to find: none is named, under kiro-cli's origin.
    assert sent["body"] == {"origin": "KIRO_CLI", "isEmailRequired": True}
    # The first host answered, so the other region is never handed the key.
    assert eu.requests == []


def test_no_digest_of_the_key_is_made_for_a_profile_lookup(hosts, monkeypatch):
    """A key is never probed for a profile, so the name cache is not asked with its digest."""
    monkeypatch.setattr(api, "_profile_cache_key", lambda *_a: pytest.fail("digested the key"))
    with control_plane() as us, control_plane() as eu:
        hosts(us, eu)
        result = key_api.fetch_usage_limits_with_api_key(_FAKE_KEY)
    assert result.usage["credits_plan"] == 1000.0 and "account" not in result.usage


def test_a_refused_email_flag_is_asked_again_without_it(hosts):
    plain_400 = (400, {"__type": "ValidationException"})
    with control_plane(plain_400, (200, USAGE_BODY)) as us, control_plane() as eu:
        hosts(us, eu)
        result = key_api.fetch_usage_limits_with_api_key(_FAKE_KEY)
    assert result.usage["credits_plan"] == 1000.0
    assert [r["body"] for r in us.requests] == [
        {"origin": "KIRO_CLI", "isEmailRequired": True},
        {"origin": "KIRO_CLI"},
    ]
    assert eu.requests == []


def test_a_key_another_region_holds_is_found_on_the_next_host(hosts):
    """A key names no region, so a host that refuses it hands over to the next."""
    with control_plane((400, _REFUSED_KEY)) as us, control_plane() as eu:
        hosts(us, eu)
        result = key_api.fetch_usage_limits_with_api_key(_FAKE_KEY)
    assert result.usage["credits_plan"] == 1000.0
    # Two regions share the second host: it is asked once.
    assert len(us.requests) == 1 and len(eu.requests) == 1


@pytest.mark.parametrize(
    ("answer", "auth_state"),
    [
        ((400, _REFUSED_KEY), api.AUTH_REJECTED),
        ((401, {}), api.AUTH_REJECTED),
        ((403, {"message": "API key access requires a paid subscription."}), api.AUTH_OTHER),
        ((500, {}), api.AUTH_OTHER),
    ],
    ids=["400-refused-key", "401", "403", "500"],
)
def test_a_key_refused_on_every_host_gives_no_reading(hosts, answer, auth_state, caplog):
    with caplog.at_level(logging.DEBUG):
        with control_plane(answer) as us, control_plane(answer) as eu:
            hosts(us, eu)
            result = key_api.fetch_usage_limits_with_api_key(_FAKE_KEY)
    assert result.usage is None and result.auth_state == auth_state
    assert us.requests and eu.requests
    assert _FAKE_KEY not in caplog.text


@pytest.mark.parametrize("silent", [(500, {}), (403, {})], ids=["500", "403"])
@pytest.mark.parametrize("first", [True, False])
def test_a_host_that_could_not_judge_the_key_leaves_it_unrefused(hosts, silent, first):
    """That host may know the key, so its credits are not said to be unavailable."""
    answers = [silent, (400, _REFUSED_KEY)] if first else [(400, _REFUSED_KEY), silent]
    with control_plane(answers[0]) as us, control_plane(answers[1]) as eu:
        hosts(us, eu)
        result = key_api.fetch_usage_limits_with_api_key(_FAKE_KEY)
    assert result == api.UsageResult(None, api.AUTH_OTHER)


def test_a_body_with_no_credit_plan_ends_the_read_on_that_host(hosts):
    """The host knew the key and has no plan to report: another host would not know it."""
    with control_plane((200, {"usageBreakdownList": []})) as us, control_plane() as eu:
        hosts(us, eu)
        result = key_api.fetch_usage_limits_with_api_key(_FAKE_KEY)
    assert result.usage is None and result.auth_state == api.AUTH_OTHER
    assert eu.requests == []


def test_no_redirect_is_followed_with_the_key(hosts, caplog):
    """A host that answers with a redirect is a failed read: the key is never sent on."""
    with control_plane() as elsewhere:
        redirect = (302, {}, elsewhere.url)
        with caplog.at_level(logging.DEBUG):
            with control_plane(redirect) as us, control_plane((403, {})) as eu:
                hosts(us, eu)
                result = key_api.fetch_usage_limits_with_api_key(_FAKE_KEY)
    assert result.usage is None
    assert elsewhere.requests == []
    assert _FAKE_KEY not in caplog.text


@pytest.mark.parametrize("error", [api._RequestError("connect refused"), RuntimeError("odd")])
def test_a_transport_failure_is_a_failed_read_not_an_error(monkeypatch, caplog, error):
    """A host that cannot be reached, or any unforeseen failure, raises nothing and
    logs nothing about the request."""
    calls: list[str] = []

    def fail(token, target, payload, *, endpoint=None, token_type=""):
        calls.append(str(endpoint))
        raise error

    monkeypatch.setattr(api, "_API_DEGRADED_WARNED", False)
    monkeypatch.setattr(api, "_post", fail)
    with caplog.at_level(logging.DEBUG):
        result = key_api.fetch_usage_limits_with_api_key(_FAKE_KEY)
    assert result.usage is None and result.auth_state == api.AUTH_OTHER
    assert calls and all(url.startswith("https://management.") for url in calls)
    assert _FAKE_KEY not in caplog.text


def test_a_blank_key_sends_nothing(hosts):
    with control_plane() as us, control_plane() as eu:
        hosts(us, eu)
        result = key_api.fetch_usage_limits_with_api_key("")
    assert result == api.UsageResult(None, api.AUTH_NO_CREDENTIAL)
    assert us.requests == [] and eu.requests == []


class TestReadKeyUsage:
    """The async read the usage refresh calls: one key, bracketed by its account key."""

    @pytest.fixture
    def signin(self, monkeypatch):
        state = SimpleNamespace(
            key=_FAKE_KEY,
            now=engine_sign_in.EngineSignIn(
                engine_sign_in.API_KEY, engine_sign_in.api_key_identity(_FAKE_KEY)
            ),
        )
        monkeypatch.setattr(engine_sign_in, "engine_route_api_key", lambda: state.key)
        monkeypatch.setattr(engine_sign_in, "engine_sign_in", lambda *_a, **_kw: state.now)
        return state

    @pytest.mark.asyncio
    async def test_the_answer_for_the_same_key_carries_no_key(self, signin, hosts):
        with control_plane() as us, control_plane() as eu:
            hosts(us, eu)
            result = await key_api.read_key_usage(signin.now.identity)
        assert result.usage["credits_plan"] == 1000.0
        assert _FAKE_KEY not in repr(result) and signin.now.identity not in repr(result)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "after",
        [
            engine_sign_in.EngineSignIn(engine_sign_in.API_KEY, "api-key:another"),
            engine_sign_in.EngineSignIn(engine_sign_in.LOGIN, "vault-fp", key_ignored=True),
            engine_sign_in.EngineSignIn(engine_sign_in.NONE),
        ],
        ids=["key-swapped", "sign-in-added", "key-removed"],
    )
    async def test_a_sign_in_that_moved_during_the_read_gets_no_reading(self, signin, hosts, after):
        before = signin.now.identity
        with control_plane() as us, control_plane() as eu:
            hosts(us, eu)
            signin.now = after
            assert await key_api.read_key_usage(before) is None

    @pytest.mark.asyncio
    async def test_a_refused_read_is_no_reading_for_the_same_key(self, signin, hosts):
        with control_plane((403, {})) as us, control_plane((403, {})) as eu:
            hosts(us, eu)
            result = await key_api.read_key_usage(signin.now.identity)
        assert result == api.UsageResult(None, api.AUTH_OTHER)

    @pytest.mark.asyncio
    async def test_credits_used_and_no_limit_is_reported_as_such(self, signin, hosts):
        """The service knows the key and reports no credit limit: the refresh shows
        that, not "running on a key"."""
        no_limit = {"usageBreakdownList": [{"resourceType": "CREDIT", "currentUsage": 12}]}
        with control_plane((200, no_limit)) as us, control_plane() as eu:
            hosts(us, eu)
            result = await key_api.read_key_usage(signin.now.identity)
        assert result.usage is None and result.plan_without_limit is True
