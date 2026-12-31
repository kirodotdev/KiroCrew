"""A wall clock stepped forward and back must not revive a revoked credential.

Two dashboard stores keep a record that refuses a credential until its own expiry:
the revoked access-cookie nonces, and the refresh store's spent jtis and revoked
chains. Each keeps a record ``REVOCATION_RECORD_MARGIN_SECS`` past its expiry before
pruning it, so a clock set ahead past the expiry, a write that stores the pruned set,
and the clock set back cannot bring the credential back. Clocks are frozen by
replacing each module's ``time``.
"""

from __future__ import annotations

import json
import time

import pytest
from token_auth_helpers import clear_nonces  # noqa: F401 -- the autouse fixture registers by import

import kiro_crew.dashboard.refresh_tokens as refresh_tokens
import kiro_crew.dashboard.token_auth as token_auth
import kiro_crew.dashboard.token_auth_tokens as token_auth_tokens
from kiro_crew.dashboard.refresh_tokens import RefreshStateManager
from kiro_crew.dashboard.token_auth import (
    MAX_SESSION_TTL_SECS,
    generate_token,
    revoke_access_cookie,
    validate_token,
)

_HOUR = 3600.0
_START = 1_800_000_000.0
# Read with a default so the file also runs against a tree without the margin.
REVOCATION_RECORD_MARGIN_SECS = getattr(refresh_tokens, "REVOCATION_RECORD_MARGIN_SECS", 30 * 86400)


class _Clock:
    """Stands in for a module's ``time``: a settable wall clock and monotonic clock."""

    def __init__(self) -> None:
        self.wall = _START
        self.mono = 5_000.0

    def time(self) -> float:
        return self.wall

    def monotonic(self) -> float:
        return self.mono

    def __getattr__(self, name: str):
        return getattr(time, name)


class _WallClock(_Clock):
    """A frozen wall clock and refresh grace clock; every other ``time`` function is real."""

    monotonic = property(lambda self: time.monotonic)  # type: ignore[assignment]

    def grace(self) -> float:
        return self.mono


@pytest.fixture
def wall(monkeypatch) -> _WallClock:
    clock = _WallClock()
    # Through the facade: it mirrors the clock into every token_auth member that binds time.
    monkeypatch.setattr(token_auth, "time", clock)
    monkeypatch.setattr(refresh_tokens, "time", clock)
    # The refresh grace window also reads this clock; held still, so a host pause
    # between recording a rotation and looking it up cannot expire it.
    monkeypatch.setattr(refresh_tokens, "grace_clock_now", clock.grace)
    return clock


def _restart_cookie_store(monkeypatch) -> None:
    """Drop the store singleton so the next check reads the file afresh, like a restart."""
    monkeypatch.setattr(token_auth, "_revoked_store_singleton", None)


def _cookie(user: str) -> str:
    """A sign-in token whose session cookie lives the full 20 h."""
    return generate_token(user, MAX_SESSION_TTL_SECS)


def _nonce(token: str) -> str:
    return json.loads(token_auth_tokens._b64url_decode(token.split(".")[0]))["nonce"]


# -- The ticket's cases --------------------------------------------------------


def test_logged_out_cookie_stays_revoked_after_clock_steps_ahead_and_back(wall, monkeypatch):
    first = _cookie("alice")
    assert revoke_access_cookie(first) is True
    # Past the cookie's 20 h life: a second logout writes the store.
    wall.wall = _START + MAX_SESSION_TTL_SECS + _HOUR
    assert revoke_access_cookie(_cookie("bob")) is True
    wall.wall = _START
    _restart_cookie_store(monkeypatch)
    assert validate_token(first, use_session_exp=True) == (False, "", "session revoked")


def test_spent_refresh_jti_stays_consumed_after_clock_steps_ahead_and_back(wall, tmp_path):
    path = tmp_path / "refresh_chains.json"
    store = RefreshStateManager(state_path=path)
    assert store.mark_consumed("jti-one", "chain-1", _START + 20 * _HOUR, "1.2.3.4", "{}")
    wall.wall = _START + 21 * _HOUR
    assert store.mark_consumed("jti-two", "chain-1", wall.wall + 20 * _HOUR, "1.2.3.4", "{}")
    wall.wall = _START
    assert RefreshStateManager(state_path=path).is_consumed("jti-one") is True


def test_revoked_chain_stays_revoked_after_clock_steps_ahead_and_back(wall, tmp_path):
    path = tmp_path / "refresh_chains.json"
    store = RefreshStateManager(state_path=path)
    assert store.revoke_chain("chain-1", _START + 20 * _HOUR)
    wall.wall = _START + 21 * _HOUR
    assert store.revoke_chain("chain-2", wall.wall + 20 * _HOUR)
    wall.wall = _START
    assert RefreshStateManager(state_path=path).is_chain_revoked("chain-1") is True


# -- Legitimate use is unchanged ----------------------------------------------


def test_logout_then_login_works(wall):
    old = _cookie("alice")
    assert revoke_access_cookie(old) is True
    wall.wall += 60
    new = _cookie("alice")
    assert validate_token(new, use_session_exp=True)[0] is True
    assert validate_token(old, use_session_exp=True)[2] == "session revoked"


def test_expired_cookie_still_refused_by_expiry_check(wall):
    cookie = _cookie("alice")
    assert revoke_access_cookie(cookie) is True
    unrevoked = _cookie("bob")
    wall.wall = _START + MAX_SESSION_TTL_SECS + 1
    assert validate_token(cookie, use_session_exp=True) == (False, "", "token expired")
    assert validate_token(unrevoked, use_session_exp=True) == (False, "", "token expired")


def test_refresh_rotation_without_clock_shift_unchanged(wall, tmp_path):
    path = tmp_path / "refresh_chains.json"
    store = RefreshStateManager(state_path=path)
    assert store.mark_consumed("jti-one", "chain-1", _START + 20 * _HOUR, "1.2.3.4", "{}")
    wall.wall += 60
    assert store.mark_consumed("jti-two", "chain-1", wall.wall + 20 * _HOUR, "1.2.3.4", "{}")
    assert store.is_consumed("jti-one") and store.is_consumed("jti-two")
    assert store.is_consumed("jti-three") is False
    assert store.grace_replacement("chain-1", "jti-two", "1.2.3.4", now=wall.wall + 1) == "{}"
    reloaded = RefreshStateManager(state_path=path)
    assert reloaded.is_consumed("jti-one") and reloaded.is_consumed("jti-two")
    assert reloaded.is_chain_revoked("chain-1") is False


def test_cookie_store_file_prunes_records_past_the_margin(wall, tmp_path, monkeypatch):
    old_exp = _START + MAX_SESSION_TTL_SECS
    assert revoke_access_cookie(_cookie("alice")) is True
    path = tmp_path / "token_revoked_nonces.json"
    # Inside the margin the record is kept; past it the next write drops it.
    wall.wall = old_exp + REVOCATION_RECORD_MARGIN_SECS
    assert revoke_access_cookie(_cookie("bob")) is True
    assert len(json.loads(path.read_text(encoding="utf-8"))["revoked_nonces"]) == 2
    wall.wall = old_exp + REVOCATION_RECORD_MARGIN_SECS + 1
    latest = _cookie("carol")
    assert revoke_access_cookie(latest) is True
    kept = [e["nonce"] for e in json.loads(path.read_text(encoding="utf-8"))["revoked_nonces"]]
    assert len(kept) == 2 and _nonce(latest) in kept
    # A lapsed record on disk is skipped on load.
    wall.wall = old_exp + MAX_SESSION_TTL_SECS + 2 * REVOCATION_RECORD_MARGIN_SECS + 2
    _restart_cookie_store(monkeypatch)
    assert token_auth._get_revoked_store().is_revoked(_nonce(latest)) is False
    assert token_auth._get_revoked_store()._revoked == {}


def test_refresh_store_prunes_records_past_the_margin(wall, tmp_path):
    path = tmp_path / "refresh_chains.json"
    store = RefreshStateManager(state_path=path)
    exp = _START + 20 * _HOUR
    assert store.mark_consumed("jti-one", "chain-1", exp, "1.2.3.4", "{}", peer_key="ts:node:a")
    assert store.revoke_chain("chain-2", exp)
    store.evict_expired(exp + REVOCATION_RECORD_MARGIN_SECS)
    assert store.is_consumed("jti-one") and store.is_chain_revoked("chain-2")
    assert store.chain_peer("chain-1") == "ts:node:a"
    store.evict_expired(exp + REVOCATION_RECORD_MARGIN_SECS + 1)
    assert not store.is_consumed("jti-one") and not store.is_chain_revoked("chain-2")
    assert store.chain_peer("chain-1") == ""
