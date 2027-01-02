"""The login nonce: made by each sign-in's save, kept by every refresh, and added by the
first refresh of a token stored before it existed."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from kiro_crew.auth.refresh import ensure_fresh
from kiro_crew.auth.service import KasLoginService
from kiro_crew.auth.store import KasToken, TokenStore

pytestmark = pytest.mark.asyncio

#: ``auth.store.LOGIN_NONCE_EXTRA_KEY``, spelled out so the stored shape reads plainly.
LOGIN_NONCE_EXTRA_KEY = "login_nonce"


class _Resp:
    def __init__(self, payload):
        self.status = 200
        self._payload = payload
        self.headers: dict[str, str] = {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def json(self, *, content_type: str | None = "application/json"):
        return self._payload


class _Session:
    def __init__(self, *payloads):
        self._payloads = list(payloads)

    def post(self, url, **_kw):
        return _Resp(self._payloads.pop(0))


#: An expiry long past: a token with it is due for refresh whatever the margin or the clock.
_LONG_AGO = datetime(2000, 1, 1, tzinfo=timezone.utc)


def _idc(refresh: str = "rt-1", *, stale: bool = False, **extra) -> KasToken:
    return KasToken(
        access_token="at",
        expires_at=_LONG_AGO if stale else datetime.now(timezone.utc) + timedelta(hours=1),
        provider="Enterprise",
        identity="identity_center",
        refresh_token=refresh,
        profile_arn="arn:x",
        region="us-east-1",
        client_id="cid",
        client_secret="csec",
        extra={"start_url": "https://start.example.com/start", **extra},
    )


async def test_each_sign_in_saves_a_new_login_nonce(tmp_path: Path):
    store = TokenStore(tmp_path)
    service = KasLoginService(store)
    seen = []
    for _ in range(2):
        assert (await service._save_token(_idc()))["status"] == "authorized"
        seen.append(store.load("identity_center").extra[LOGIN_NONCE_EXTRA_KEY])
    assert all(seen) and seen[0] != seen[1]


@pytest.mark.parametrize("rotate", [True, False], ids=["rotates", "keeps"])
async def test_a_refresh_keeps_the_login_nonce(tmp_path: Path, rotate):
    store = TokenStore(tmp_path)
    stale = _idc(stale=True, **{LOGIN_NONCE_EXTRA_KEY: "n-1"})
    store.save(stale)
    reply = {
        "accessToken": "new",
        "expiresIn": 3600,
        **({"refreshToken": "rt-2"} if rotate else {}),
    }
    session = _Session(reply)
    out = await ensure_fresh(store, stale, session=session)
    assert session._payloads == [] and out.access_token == "new"  # the refresh was sent
    assert out.refresh_token == ("rt-2" if rotate else "rt-1")
    assert out.extra[LOGIN_NONCE_EXTRA_KEY] == "n-1"
    assert store.load("identity_center").extra[LOGIN_NONCE_EXTRA_KEY] == "n-1"


async def test_the_first_refresh_of_an_old_token_adds_a_nonce_and_keeps_it(tmp_path: Path):
    store = TokenStore(tmp_path)
    stale = _idc(stale=True)
    store.save(stale)
    first = await ensure_fresh(
        store,
        stale,
        # An expiry of now is inside any refresh margin, so the next read refreshes.
        session=_Session({"accessToken": "a2", "expiresIn": 0, "refreshToken": "rt-2"}),
    )
    nonce = first.extra[LOGIN_NONCE_EXTRA_KEY]
    assert nonce and store.load("identity_center").extra[LOGIN_NONCE_EXTRA_KEY] == nonce
    assert first.access_token == "a2"  # the first refresh was sent
    session = _Session({"accessToken": "a3", "expiresIn": 3600, "refreshToken": "rt-3"})
    second = await ensure_fresh(store, first, session=session)
    assert session._payloads == [] and second.refresh_token == "rt-3"  # and the second
    assert second.extra[LOGIN_NONCE_EXTRA_KEY] == nonce
