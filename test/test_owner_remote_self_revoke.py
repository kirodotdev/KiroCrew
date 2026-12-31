"""No token of an ``owner_remote`` grant ends it at ``/oauth/revoke``.

Only the owner's revoke route does. An ``entry`` grant's own token still gives its
grant up."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from aiohttp.test_utils import make_mocked_request

from kiro_crew.dashboard import crew_api_auth, crew_api_owner_remote
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_entry as entry

OWNER = "owner"
ISSUER = "http://127.0.0.1:1"
START = 4_102_444_800.0


@pytest.fixture
def clock() -> SimpleNamespace:
    return SimpleNamespace(now=START)


@pytest.fixture
def store(tmp_path, clock, monkeypatch) -> la.LocalAuthorization:
    rows = Mock(spec=["log_api_access"])
    monkeypatch.setattr(la, "sel", lambda: rows)
    monkeypatch.setattr(entry, "sel", lambda: rows)
    return la.LocalAuthorization(
        tmp_path / "local-grants" / "state.json", b"k" * 32, clock=lambda: clock.now
    )


def _made(store, kind: str) -> tuple[str, str, str]:
    terms = entry.EntryTerms("Night runner", ["responses:write"], [], {}, None, 1, kind)
    grant, client_id, secret = entry.create(store, terms, caller=OWNER)
    return grant["grant_id"], client_id, secret


def _token(store, client_id: str, secret: str) -> str:
    return entry.access_token(store, client_id, secret, ISSUER)[1]["access_token"]


@pytest.mark.parametrize("which", ["before_renewal", "after_renewal", "expired"])
def test_no_token_of_an_owner_remote_grant_gives_it_up(store, clock, which) -> None:
    grant_id, client_id, secret = _made(store, la.KIND_OWNER_REMOTE)
    old = _token(store, client_id, secret)
    _, _, new_secret = entry.renew(store, grant_id, 30, caller=OWNER)
    new = _token(store, client_id, new_secret)
    presented = {"before_renewal": old, "after_renewal": new, "expired": new}[which]
    if which == "expired":
        clock.now += 2 * la.ACCESS_TTL_SECS
    stored = Path(store._path).read_bytes()

    assert store.revoke_token(presented) is False

    assert Path(store._path).read_bytes() == stored
    fresh = store.verify(_token(store, client_id, new_secret))
    assert fresh is not None and fresh.grant_id == grant_id
    assert not crew_api_owner_remote.stopped(fresh, store)
    # The owner's revoke route still ends it.
    assert store.revoke_grant(grant_id, caller=OWNER)
    assert store.verify(new) is None


def test_an_entry_grant_still_gives_itself_up(store) -> None:
    grant_id, client_id, secret = _made(store, la.KIND_ENTRY)
    token = _token(store, client_id, secret)
    assert store.revoke_token(token) is True
    assert store.verify(token) is None


@pytest.mark.asyncio
async def test_an_open_remote_request_is_not_judged_again():
    """The documented limit: a revoke refuses the next request, not one already let in."""
    request = make_mocked_request("GET", "/v1/responses/resp_1")
    request[crew_api_owner_remote.REMOTE_KEY] = object()
    key = ("GET", "/v1/responses/{response_id}")
    assert await crew_api_auth.route_refusal_now(request, key) is None
