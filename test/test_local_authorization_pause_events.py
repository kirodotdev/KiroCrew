"""A paused grant on the instance stream: every revoke of it is announced once, and a
pause or a resume is announced on no stream.

The event follows the stored record: a call that stores a paused grant as revoked
sends ``grant.revoked``; a pause, a resume and a revoke that stores nothing send none.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import Mock

import pytest
from test_crew_api_conversations import _Clock
from test_local_authorization import ISSUER, REDIRECT, SUBJECT, VERIFIER, _code, _pending, _tokens

from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard.crew_api_instance_events import GRANT_REVOKED, OWNER_STREAM, InstanceLog
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
def log(tmp_path, clock, monkeypatch) -> InstanceLog:
    # Its lines are read right after a revoke: wait for them however slow the disk is.
    monkeypatch.setattr(
        "kiro_crew.dashboard.local_authorization_streams.WAIT_SECS", FALLBACK_TIMEOUT_SECS
    )
    return InstanceLog(directory=tmp_path / "instance", clock=clock)


@pytest.fixture
def grants(tmp_path, clock, log, monkeypatch) -> la.LocalAuthorization:
    monkeypatch.setattr(la, "sel", lambda: Mock(spec=["log_api_access"]))
    return la.LocalAuthorization(
        tmp_path / "local-grants" / "state.json", b"k" * 32, clock, instance_events=log
    )


def _revoked(log: InstanceLog) -> list[str]:
    events: list[dict[str, Any]] = list(log.events_after(OWNER_STREAM, 0, 1000)["events"])
    return [e["data"]["grant_id"] for e in events if e["type"] == GRANT_REVOKED]


def _pause(grants: la.LocalAuthorization, grant_id: str) -> None:
    assert grants.update(grant_id, pause=True, bots=None, caller=SUBJECT) is not None


def test_a_pause_and_a_resume_send_nothing(grants, clock, log) -> None:
    tokens = _tokens(grants, clock)
    _pause(grants, tokens["grant_id"])
    grants.resume(tokens["grant_id"], caller=SUBJECT)
    assert _revoked(log) == []
    assert list(log.events_after(OWNER_STREAM, 0, 1000)["events"]) == []


def test_the_owner_revoking_a_paused_grant_is_announced_once(grants, clock, log) -> None:
    tokens = _tokens(grants, clock)
    _pause(grants, tokens["grant_id"])
    assert grants.revoke_grant(tokens["grant_id"], caller=SUBJECT) is True
    assert grants.revoke_grant(tokens["grant_id"], caller=SUBJECT) is True
    assert _revoked(log) == [tokens["grant_id"]]


def test_a_paused_app_giving_up_its_grant_is_announced_once(grants, clock, log) -> None:
    tokens = _tokens(grants, clock)
    _pause(grants, tokens["grant_id"])
    assert grants.revoke_token(tokens["refresh_token"]) is True
    assert grants.revoke_token(tokens["refresh_token"]) is False
    assert _revoked(log) == [tokens["grant_id"]]


def test_a_code_used_twice_on_a_paused_grant_is_announced_once(grants, clock, log) -> None:
    request_id = _pending(grants)
    grants.decide(request_id, True, caller=SUBJECT)
    code = _code(grants, clock, request_id)
    tokens = grants.exchange_code("notely-desktop", code, REDIRECT, VERIFIER, ISSUER)
    _pause(grants, tokens["grant_id"])
    for _ in range(2):
        with pytest.raises(la.AuthError):
            grants.exchange_code("notely-desktop", code, REDIRECT, VERIFIER, ISSUER)
    assert _revoked(log) == [tokens["grant_id"]]
    assert grants.verify(tokens["access_token"]) is None


def test_a_refresh_token_that_comes_back_on_a_paused_grant_is_announced(grants, clock, log) -> None:
    first = _tokens(grants, clock)
    _pause(grants, first["grant_id"])
    grants.refresh("notely-desktop", first["refresh_token"], "", ISSUER)
    with pytest.raises(la.AuthError):
        grants.refresh("notely-desktop", first["refresh_token"], "", ISSUER)
    assert _revoked(log) == [first["grant_id"]]
    assert grants.verify(first["access_token"]) is None
