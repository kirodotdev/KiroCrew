"""Unit tests for the refresh-token module.

Covers TR-U-* test cases from docs/system-specs/modules/dashboard-token-auth.md.

These tests exercise generate_refresh_token / validate_refresh_token /
RefreshStateManager directly. Handler integration tests are out of scope
here (they need an aiohttp test client and live in test_handlers_*.py
files that don't yet exist for this surface).
"""

from __future__ import annotations

import concurrent.futures
import errno
import json
import os
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew.dashboard import refresh_tokens as _refresh_tokens
from kiro_crew.dashboard.refresh_tokens import (
    MAX_REFRESH_TTL_SECS,
    REFRESH_GRACE_SECS,
    RefreshStateManager,
    cookie_jar_needs_pruning,
    foreign_port_cookies,
    generate_refresh_token,
    refresh_cookie_name,
    validate_refresh_token,
)

# How long past its expiry a refusal record is kept (0 before the margin existed).
REVOCATION_RECORD_MARGIN_SECS = getattr(_refresh_tokens, "REVOCATION_RECORD_MARGIN_SECS", 0)

# -- Fixtures -----------------------------------------------------------------


@pytest.fixture()
def isolated_state(tmp_path: Path):
    """Patch the module singleton's state path to a temp dir for isolation.

    Each test gets a fresh RefreshStateManager backed by a fresh file so
    cross-test pollution is impossible.
    """
    state_file = tmp_path / "refresh_chains.json"
    mgr = RefreshStateManager(state_path=state_file)

    # Force the module-level singleton to point at our isolated manager
    with patch(
        "kiro_crew.dashboard.refresh_tokens._state_singleton",
        mgr,
    ):
        yield mgr


# -- generate_refresh_token (TR-U-01..04) -------------------------------------


def test_tr_u_01_generate_basic():
    """Returns dotted token, fresh chain_id (12 hex), fresh jti (24 hex)."""
    token, chain_id, jti, exp = generate_refresh_token("alice", family="fam")
    assert "." in token
    assert len(chain_id) == 12
    assert len(jti) == 24
    # All hex characters
    int(chain_id, 16)
    int(jti, 16)
    # Exp is roughly 30 days out
    delta = exp - time.time()
    assert MAX_REFRESH_TTL_SECS - 5 < delta <= MAX_REFRESH_TTL_SECS


def test_tr_u_02_generate_with_chain_id():
    """Passing chain_id continues an existing chain."""
    token, chain_id, _jti, _exp = generate_refresh_token(
        "alice", family="fam", chain_id="abc123def456"
    )
    assert chain_id == "abc123def456"
    # Token decodes back to the same chain_id
    valid, _user, _reason, decoded_chain, _decoded_jti, _exp = validate_refresh_token(token)
    assert valid is True
    assert decoded_chain == "abc123def456"


def test_tr_u_03_jti_chain_uniqueness():
    """Two back-to-back mints have different jti AND different chain_id."""
    _t1, c1, j1, _ = generate_refresh_token("alice", family="fam")
    _t2, c2, j2, _ = generate_refresh_token("alice", family="fam")
    assert j1 != j2
    assert c1 != c2


def test_tr_u_04_session_exp_within_max():
    """session_exp - iat is exactly MAX_REFRESH_TTL_SECS."""
    token, _chain, _jti, exp = generate_refresh_token("alice", family="fam")
    parts = token.split(".")
    import base64

    payload_bytes = base64.urlsafe_b64decode(parts[0] + "=" * (4 - len(parts[0]) % 4))
    payload = json.loads(payload_bytes)
    diff = payload["session_exp"] - payload["iat"]
    assert abs(diff - MAX_REFRESH_TTL_SECS) < 1.0


# -- validate_refresh_token (TR-U-05..10) ------------------------------------


def test_tr_u_05_validate_happy_path():
    token, chain_id, jti, _exp = generate_refresh_token("alice", family="fam")
    valid, user, reason, decoded_chain, decoded_jti, _exp = validate_refresh_token(token)
    assert valid is True
    assert user == "alice"
    assert reason == ""
    assert decoded_chain == chain_id
    assert decoded_jti == jti


def test_tr_u_06_validate_tampered_signature():
    token, _chain, _jti, _exp = generate_refresh_token("alice", family="fam")
    # Tamper the signature
    parts = token.split(".")
    tampered = f"{parts[0]}.{'A' * len(parts[1])}"
    valid, _user, reason, _c, _j, _e = validate_refresh_token(tampered)
    assert valid is False
    assert reason == "bad signature"


def test_tr_u_07_validate_expired():
    """Expiry checks fire when session_exp is in the past."""
    # Mint with a 1-second TTL, sleep, validate
    token, _chain, _jti, _exp = generate_refresh_token("alice", family="fam", ttl_seconds=1)
    time.sleep(1.1)
    valid, _user, reason, _c, _j, _e = validate_refresh_token(token)
    assert valid is False
    assert reason == "expired"


def test_tr_u_08_validate_wrong_kind():
    """Access tokens (kind != 'refresh') are rejected."""
    # generate_token (the access token) doesn't set kind=refresh
    from kiro_crew.dashboard.token_auth import generate_token

    access = generate_token("alice")
    valid, _user, reason, _c, _j, _e = validate_refresh_token(access)
    assert valid is False
    assert reason == "wrong token kind"


def test_tr_u_09_validate_malformed_no_dot():
    valid, _user, reason, _c, _j, _e = validate_refresh_token("notatokenatall")
    assert valid is False
    assert reason == "malformed token"


def test_tr_u_10_validate_empty():
    valid, _user, reason, _c, _j, _e = validate_refresh_token("")
    assert valid is False
    assert reason == "malformed token"


# -- RefreshStateManager (TR-U-11..18) ---------------------------------------


def test_tr_u_11_mark_and_check_consumed(isolated_state: RefreshStateManager):
    isolated_state.mark_consumed(
        "jti1", chain_id="c1", exp=time.time() + 30 * 86400, ip="1.2.3.4", replacement="{}"
    )
    assert isolated_state.is_consumed("jti1") is True
    assert isolated_state.is_consumed("jti2") is False


def test_tr_u_12_mark_consumed_idempotent(isolated_state: RefreshStateManager):
    isolated_state.mark_consumed(
        "jti1", chain_id="c1", exp=time.time() + 30 * 86400, ip="1.2.3.4", replacement="{}"
    )
    # Second call should not error
    isolated_state.mark_consumed(
        "jti1", chain_id="c1", exp=time.time() + 30 * 86400, ip="5.6.7.8", replacement="{}"
    )
    assert isolated_state.is_consumed("jti1") is True


def test_tr_u_13_revoke_chain(isolated_state: RefreshStateManager):
    isolated_state.revoke_chain("c1", time.time() + 30 * 86400)
    assert isolated_state.is_chain_revoked("c1") is True
    assert isolated_state.is_chain_revoked("c2") is False


def test_tr_u_14_validate_rejects_revoked_chain(isolated_state: RefreshStateManager):
    token, chain_id, _jti, _exp = generate_refresh_token("alice", family="fam")
    isolated_state.revoke_chain(chain_id, time.time() + 30 * 86400)
    valid, _user, reason, _c, _j, _e = validate_refresh_token(token)
    assert valid is False
    assert reason == "chain revoked"


def test_tr_u_15_evict_expired(isolated_state: RefreshStateManager):
    isolated_state.mark_consumed(
        "jti_old", chain_id="c1", exp=time.time() - 10, ip="1.2.3.4", replacement="{}"
    )
    isolated_state.mark_consumed(
        "jti_new", chain_id="c1", exp=time.time() + 86400, ip="1.2.3.4", replacement="{}"
    )
    # A spent id is kept for the margin past its expiry, then evicted.
    isolated_state.evict_expired(now=time.time())
    assert isolated_state.is_consumed("jti_old") is True
    isolated_state.evict_expired(now=time.time() + REVOCATION_RECORD_MARGIN_SECS)
    assert isolated_state.is_consumed("jti_old") is False
    assert isolated_state.is_consumed("jti_new") is True


def test_tr_u_15a_mark_consumed_auto_evicts_expired(tmp_path: Path):
    """mark_consumed must call evict_expired so the on-disk file cannot
    grow without bound (e.g. an attacker pumping rotations with a stolen
    refresh cookie before reuse-detection fires).
    """
    state_file = tmp_path / "rt.json"
    mgr = RefreshStateManager(state_path=state_file)
    # Seed an already-expired entry directly (bypassing mark_consumed)
    with mgr._lock:  # noqa: SLF001 — test-only direct access
        mgr._consumed_jtis["expired_jti"] = time.time() - 10 - REVOCATION_RECORD_MARGIN_SECS
    assert mgr.is_consumed("expired_jti") is True
    # A fresh mark_consumed call must evict the expired one.
    mgr.mark_consumed(
        "fresh", chain_id="c1", exp=time.time() + 86400, ip="1.1.1.1", replacement="{}"
    )
    assert mgr.is_consumed("expired_jti") is False
    assert mgr.is_consumed("fresh") is True


def test_tr_u_15b_revoke_chain_auto_evicts_expired(tmp_path: Path):
    """revoke_chain must also auto-evict so revocation of an expired chain
    does not stash a permanent record.
    """
    state_file = tmp_path / "rt.json"
    mgr = RefreshStateManager(state_path=state_file)
    with mgr._lock:  # noqa: SLF001
        mgr._revoked_chains["c_expired"] = time.time() - 10 - REVOCATION_RECORD_MARGIN_SECS
    assert mgr.is_chain_revoked("c_expired") is True
    mgr.revoke_chain("c_active", time.time() + 86400)
    assert mgr.is_chain_revoked("c_expired") is False
    assert mgr.is_chain_revoked("c_active") is True


def test_tr_u_15c_handler_rate_limiter_caps_per_ip():
    """_rate_limited returns True on the (max+1)-th call within the window.

    Defense-in-depth against an attacker pumping rotations.
    """
    from kiro_crew.dashboard.handlers import auth_refresh

    # Fresh bucket for this IP to avoid cross-test pollution
    auth_refresh._refresh_rate_buckets.pop("198.51.100.7", None)
    now = 1_000_000.0
    cap = auth_refresh._REFRESH_RATE_MAX_CALLS
    # First `cap` calls allowed
    for i in range(cap):
        assert auth_refresh._rate_limited("198.51.100.7", now=now + i * 0.1) is False
    # (cap+1)-th call is denied
    assert auth_refresh._rate_limited("198.51.100.7", now=now + cap * 0.1) is True
    # After the window slides, allowed again
    later = now + auth_refresh._REFRESH_RATE_WINDOW_SECS + 1
    assert auth_refresh._rate_limited("198.51.100.7", now=later) is False


def test_tr_u_15d_handler_rate_limiter_per_ip_isolation():
    """Rate-limit buckets must not cross-contaminate between source IPs."""
    from kiro_crew.dashboard.handlers import auth_refresh

    auth_refresh._refresh_rate_buckets.pop("203.0.113.1", None)
    auth_refresh._refresh_rate_buckets.pop("203.0.113.2", None)
    now = 2_000_000.0
    cap = auth_refresh._REFRESH_RATE_MAX_CALLS
    # Saturate IP A
    for i in range(cap):
        auth_refresh._rate_limited("203.0.113.1", now=now + i * 0.1)
    assert auth_refresh._rate_limited("203.0.113.1", now=now + cap * 0.1) is True
    # IP B starts fresh — saturating A must not affect B
    assert auth_refresh._rate_limited("203.0.113.2", now=now + cap * 0.1) is False


def test_tr_u_15e_handler_rate_limiter_empty_ip_fails_closed():
    """Empty client_ip MUST fail closed: an empty IP means we cannot
    rate-limit, so we deny outright (deny-by-default). Bucketing under a
    shared sentinel would still allow 60/min, which is not fail-closed.
    """
    from kiro_crew.dashboard.handlers import auth_refresh

    # First empty-IP call denied (no bucket lookup, immediate deny)
    assert auth_refresh._rate_limited("", now=1.0) is True
    # Second one too — never any allowance for unknown-IP requests
    assert auth_refresh._rate_limited("", now=2.0) is True
    # And they don't pollute any real bucket — a known IP works fine
    assert auth_refresh._rate_limited("198.51.100.99", now=3.0) is False


def test_tr_u_15f_rate_buckets_evict_stale_ips():
    """Regression: the per-IP rate-bucket map must not grow without bound.

    Every distinct source IP that hits /api/auth/refresh would otherwise leave a
    permanent entry (an empty deque once its timestamps aged past the window),
    so a wide spread of one-shot client IPs (or a spoofed-XFF pump) slowly
    leaked memory. The periodic sweep must evict stale/empty buckets.
    """
    from kiro_crew.dashboard.handlers import auth_refresh as ar

    # Isolate: clear the map and force a sweep on the next call.
    with ar._refresh_rate_lock:
        ar._refresh_rate_buckets.clear()
        ar._refresh_rate_last_sweep = float("-inf")

    base = 5_000_000.0
    # Two one-shot IPs each record a single call at t=base.
    assert ar._rate_limited("192.0.2.10", now=base) is False
    assert ar._rate_limited("192.0.2.11", now=base) is False
    assert "192.0.2.10" in ar._refresh_rate_buckets
    assert "192.0.2.11" in ar._refresh_rate_buckets

    # Well past the window + sweep interval, a DIFFERENT IP calls in. The sweep
    # must evict the two now-stale buckets (their only timestamp aged out) while
    # keeping the fresh caller.
    later = base + ar._REFRESH_RATE_WINDOW_SECS + ar._REFRESH_RATE_SWEEP_INTERVAL_SECS + 5
    assert ar._rate_limited("192.0.2.99", now=later) is False
    assert "192.0.2.10" not in ar._refresh_rate_buckets
    assert "192.0.2.11" not in ar._refresh_rate_buckets
    assert "192.0.2.99" in ar._refresh_rate_buckets

    # Cleanup so we don't leak state into sibling tests.
    with ar._refresh_rate_lock:
        ar._refresh_rate_buckets.clear()
        ar._refresh_rate_last_sweep = float("-inf")


def test_tr_u_15g_rate_buckets_hard_capped():
    """Backstop bound: once the map is at _REFRESH_RATE_MAX_BUCKETS, a
    new source IP is rate-limited (fail-closed) rather than
    admitted by evicting a live bucket. The map never grows past the cap and
    no live bucket is dropped to make room for a newcomer."""
    from kiro_crew.dashboard.handlers import auth_refresh as ar

    with ar._refresh_rate_lock:
        ar._refresh_rate_buckets.clear()
        ar._refresh_rate_last_sweep = float("-inf")

    base = 6_000_000.0
    import collections as _c

    # Fill exactly to the cap with live (recently-active) buckets, and freeze
    # the sweep so only the fail-closed cap check governs new IPs.
    with ar._refresh_rate_lock:
        for i in range(ar._REFRESH_RATE_MAX_BUCKETS):
            ar._refresh_rate_buckets[f"live-{i}"] = _c.deque([base])
        ar._refresh_rate_last_sweep = base + 10 * ar._REFRESH_RATE_SWEEP_INTERVAL_SECS

    # A brand-new IP at capacity is DENIED (fail-closed) and NOT inserted.
    assert ar._rate_limited("172.16.0.1", now=base + 1) is True
    assert "172.16.0.1" not in ar._refresh_rate_buckets
    assert len(ar._refresh_rate_buckets) == ar._REFRESH_RATE_MAX_BUCKETS
    # An already-known live bucket is unaffected — it was never evicted.
    assert "live-0" in ar._refresh_rate_buckets
    assert ar._rate_limited("live-0", now=base + 1) is False

    with ar._refresh_rate_lock:
        ar._refresh_rate_buckets.clear()
        ar._refresh_rate_last_sweep = float("-inf")


def test_tr_u_15h_rate_buckets_capped_per_insertion_between_sweeps():
    """Regression (GPT 5.6 MEDIUM): the hard cap must hold on EVERY insertion,
    not only at the throttled sweep. Fill the map to capacity, freeze the sweep
    (so only the per-insert fail-closed cap check can bound it), then feed a
    burst of brand-new source IPs. The map must never exceed
    _REFRESH_RATE_MAX_BUCKETS."""
    from kiro_crew.dashboard.handlers import auth_refresh as ar

    with ar._refresh_rate_lock:
        ar._refresh_rate_buckets.clear()
        # Pre-fill to exactly the cap with live (recently-active) buckets.
        import collections as _c

        base = 7_000_000.0
        for i in range(ar._REFRESH_RATE_MAX_BUCKETS):
            ar._refresh_rate_buckets[f"cap-{i}"] = _c.deque([base])
        # Freeze the sweep in the future so it CANNOT run during the burst —
        # only the per-insert cap check can keep the map bounded.
        ar._refresh_rate_last_sweep = base + 10 * ar._REFRESH_RATE_SWEEP_INTERVAL_SECS

    # 200 distinct new IPs arrive within the same window (sweep frozen off).
    for i in range(200):
        ar._rate_limited(f"newip-{i}", now=base + 1 + i * 0.001)
        # Invariant checked on every insert: never over the cap.
        assert len(ar._refresh_rate_buckets) <= ar._REFRESH_RATE_MAX_BUCKETS

    with ar._refresh_rate_lock:
        ar._refresh_rate_buckets.clear()
        ar._refresh_rate_last_sweep = float("-inf")


def test_tr_u_15i_saturated_client_cannot_reset_bucket_via_cap_flood():
    """Regression (Arbiter BLOCK / GPT 5.6 MEDIUM): a rate-limited client must
    NOT be able to reset its own bucket by flooding the map to capacity.

    Without the cap guard, at capacity a NEW IP would evict the
    least-recently-active bucket. A saturated attacker never appends a
    timestamp on denied calls, so their bucket froze at exhaustion time and
    became the eviction victim under an XFF / botnet pump — letting them drop
    their own exhausted bucket and re-create a fresh full allowance. The
    fix fails closed: unseen IPs are rejected at the cap, so the attacker's
    exhausted bucket survives and they stay limited until it ages out of the
    window on its own.
    """
    from kiro_crew.dashboard.handlers import auth_refresh as ar

    with ar._refresh_rate_lock:
        ar._refresh_rate_buckets.clear()
        ar._refresh_rate_last_sweep = float("-inf")

    base = 8_000_000.0
    attacker = "203.0.113.7"
    # Attacker exhausts its full allowance within the window.
    for i in range(ar._REFRESH_RATE_MAX_CALLS):
        assert ar._rate_limited(attacker, now=base + i * 0.001) is False
    # The next call is denied — the bucket is saturated.
    assert ar._rate_limited(attacker, now=base + 1.0) is True

    # Freeze the sweep so ageing-out cannot help the attacker, then pump a
    # large flood of distinct source IPs. Under the old eviction-to-admit
    # logic this would evict the attacker's frozen bucket; fail-closed rejects
    # the flood instead and leaves the attacker's bucket intact.
    with ar._refresh_rate_lock:
        ar._refresh_rate_last_sweep = base + 10 * ar._REFRESH_RATE_SWEEP_INTERVAL_SECS
    for i in range(ar._REFRESH_RATE_MAX_BUCKETS * 2):
        ar._rate_limited(f"flood-{i}", now=base + 2.0)

    # The attacker's bucket is still present and still saturated: no reset.
    assert attacker in ar._refresh_rate_buckets
    assert ar._rate_limited(attacker, now=base + 3.0) is True
    assert len(ar._refresh_rate_buckets) <= ar._REFRESH_RATE_MAX_BUCKETS

    with ar._refresh_rate_lock:
        ar._refresh_rate_buckets.clear()
        ar._refresh_rate_last_sweep = float("-inf")


def test_tr_u_15j_new_ip_admitted_at_cap_when_stale_buckets_reclaimable():
    """Regression (Arbiter BLOCK item 2): a legitimate new source IP must be
    ADMITTED — not denied — when the map is at capacity but full of reclaimable
    stale buckets.

    If the sweep is throttled to once per window even at capacity, then
    under a sustained flood / trusted-XFF pump (or organic IP churn) that keeps
    the map pinned at _REFRESH_RATE_MAX_BUCKETS, a new legitimate
    IP was denied /api/auth/refresh for up to a window even though most buckets
    were stale and reclaimable — an availability defect inside an auth control
    surfacing as unexplained forced logouts. The fix invokes the sweep
    UNCONDITIONALLY when an insertion is refused at the cap, reclaiming dead
    space exactly when it matters.
    """
    import collections as _c

    from kiro_crew.dashboard.handlers import auth_refresh as ar

    with ar._refresh_rate_lock:
        ar._refresh_rate_buckets.clear()
        ar._refresh_rate_last_sweep = float("-inf")

    base = 9_000_000.0
    # Fill the map to EXACTLY the cap with STALE buckets — every timestamp is
    # older than the window, so they are all reclaimable by a sweep.
    stale_ts = base - ar._REFRESH_RATE_WINDOW_SECS - 100
    with ar._refresh_rate_lock:
        for i in range(ar._REFRESH_RATE_MAX_BUCKETS):
            ar._refresh_rate_buckets[f"stale-{i}"] = _c.deque([stale_ts])
        # Freeze the interval throttle in the future so ONLY the unconditional
        # cap-refusal sweep can reclaim space — proving the fix, not the throttle.
        ar._refresh_rate_last_sweep = base + 10 * ar._REFRESH_RATE_SWEEP_INTERVAL_SECS

    # A legitimate new IP arrives at capacity. Even though the interval sweep is
    # frozen off, the cap-refusal forces a sweep, the stale buckets are
    # reclaimed, and the newcomer is ADMITTED (not rate-limited).
    assert ar._rate_limited("192.0.2.200", now=base) is False
    assert "192.0.2.200" in ar._refresh_rate_buckets
    # The stale buckets were reclaimed, so the map is not pinned at cap.
    assert len(ar._refresh_rate_buckets) < ar._REFRESH_RATE_MAX_BUCKETS

    with ar._refresh_rate_lock:
        ar._refresh_rate_buckets.clear()
        ar._refresh_rate_last_sweep = float("-inf")


def test_tr_u_16_persistence_roundtrip(tmp_path: Path):
    """Writing to disk, reloading into a new manager preserves state."""
    state_file = tmp_path / "rt.json"
    mgr1 = RefreshStateManager(state_path=state_file)
    mgr1.mark_consumed(
        "jti1", chain_id="c1", exp=time.time() + 86400, ip="1.2.3.4", replacement="{}"
    )
    mgr1.revoke_chain("c2", time.time() + 86400)
    assert state_file.exists()
    # Fresh manager reads same file
    mgr2 = RefreshStateManager(state_path=state_file)
    assert mgr2.is_consumed("jti1") is True
    assert mgr2.is_chain_revoked("c2") is True


def test_tr_u_16b_unusable_staging_dir_degrades_the_store(tmp_path, monkeypatch):
    """A refused staging directory must neither publish unmasked nor fail silently.

    Publishing through the state file's own directory would put a full copy of the chain
    state at a sandbox-visible name for the length of the write, which is the exposure the
    staging directory exists to close. Dropping the write silently is no better: the caller
    has already reported a successful rotation or logout, so the next start would load a
    store missing that revocation and read it as nothing revoked.

    Degrading is both answers at once, and the existing reader fails closed on it -- so a
    spent token is REFUSED rather than accepted.
    """
    from kiro_crew.dashboard import refresh_tokens as rt

    def _refused(_home):
        raise OSError(errno.ENOTDIR, "staging directory is not usable")

    monkeypatch.setattr(rt, "auth_store_staging_dir", _refused)

    state_file = tmp_path / "rt.json"
    mgr = RefreshStateManager(state_path=state_file)
    mgr.mark_consumed(
        "spent-jti", chain_id="c1", exp=time.time() + 86400, ip="1.2.3.4", replacement="{}"
    )

    assert not state_file.exists(), (
        "the state file was published through its own unmasked directory; that is the write "
        "window the staging directory exists to close"
    )
    reason = mgr.degraded_reason()
    assert reason, (
        "the record was dropped with the store still reporting itself trustworthy, so the "
        "next start would read the missing revocation as nothing revoked"
    )
    assert "not persisted" in reason


def test_tr_u_16d_a_dropped_consumption_is_REPORTED_to_its_caller(tmp_path, monkeypatch):
    """Degrading the store is not enough: the caller about to publish must learn it failed.

    ``degraded_reason`` gates validation in THIS process only. The record that retires the
    presented jti is in memory, so the restart the store's own warning asks for loads a file
    that never saw it and clears the degradation along with it -- and the token this call was
    meant to burn authenticates again, with its replacement pair already delivered. So the
    return value has to carry the failure, or no caller can decline to publish.
    """
    from kiro_crew.dashboard import refresh_tokens as rt

    def _refused(_home):
        raise OSError(errno.ENOTDIR, "staging directory is not usable")

    monkeypatch.setattr(rt, "auth_store_staging_dir", _refused)

    mgr = RefreshStateManager(state_path=tmp_path / "rt.json")
    persisted = mgr.mark_consumed(
        "spent-jti", chain_id="c1", exp=time.time() + 86400, ip="1.2.3.4", replacement="{}"
    )

    assert persisted is False, (
        "the consumption was reported as successful while it existed only in memory, so a "
        "caller would publish a replacement pair and leave the presented token spendable "
        "after the next start"
    )


def test_tr_u_16f_a_dropped_consumption_is_ROLLED_BACK_in_memory(tmp_path, monkeypatch):
    """Reporting the failure is not enough on its own: memory must not keep the rotation.

    The caller answers False by refusing to publish and telling the client its token was not
    rotated. Leaving the jti marked spent and this rotation's payload installed as the chain's
    grace authenticator contradicts that inside the process: the client still holds the
    presented token, and the replacement the grace entry names was never delivered. A prior
    entry for the same chain must be RESTORED rather than dropped, since this rotation had no
    grounds to retire it.
    """
    from kiro_crew.dashboard import refresh_tokens as rt

    mgr = RefreshStateManager(state_path=tmp_path / "rt.json")
    earlier = mgr.mark_consumed(
        "first-jti", chain_id="c1", exp=time.time() + 86400, ip="1.2.3.4", replacement='{"a": 1}'
    )
    assert earlier is True, "the fixture's own first rotation did not persist"
    prior_grace = mgr._grace_replacements["c1"]

    def _refused(_home):
        raise OSError(errno.EACCES, "staging directory is not writable")

    monkeypatch.setattr(rt, "auth_store_staging_dir", _refused)

    persisted = mgr.mark_consumed(
        "second-jti", chain_id="c1", exp=time.time() + 86400, ip="1.2.3.4", replacement='{"b": 2}'
    )

    assert persisted is False, "the fixture did not reach the persistence failure"
    assert "second-jti" not in mgr._consumed_jtis, (
        "the jti stayed marked spent although the caller told the client its token was not "
        "rotated, so memory and the answer the client received disagree"
    )
    assert mgr._grace_replacements["c1"] == prior_grace, (
        "the chain's grace authenticator was left pointing at a replacement pair that was "
        "never delivered, which retires a record this rotation had no grounds to touch"
    )
    assert "first-jti" in mgr._consumed_jtis, (
        "the rollback removed a consumption that HAD persisted, which would let an already "
        "rotated token authenticate again"
    )


def test_tr_u_16g_another_threads_failure_does_NOT_roll_back_a_write_that_landed(tmp_path):
    """The rollback decision reads THIS call's result, never the store-wide degraded mark.

    Rotations run concurrently under ``asyncio.to_thread``, and ``_persist_failure`` is shared
    store state. A call that reads the shared field sees a sibling's failure, rolls back, and
    answers False -- so the handler returns 503 for a consumption that is durably on disk, and
    the rollback strips the grace entry while the disk record still carries the jti. The next
    start then reads that as a reuse and revokes the whole chain.

    The interleaving is reproduced at the only point where it can happen: this call's own write
    succeeds (clearing the field), and the sibling's failing write lands immediately afterwards
    (setting it again), which is what the sibling's own ``_persist`` does. Setting the field
    BEFORE the call proves nothing -- a successful write clears it on the way past.
    """
    state_file = tmp_path / "rt.json"
    mgr = RefreshStateManager(state_path=state_file)
    real = mgr._persist

    def _persist_then_a_sibling_fails() -> str:
        mine = real()
        mgr._persist_failure = "the last record was not persisted (another thread's write)"
        return mine

    mgr._persist = _persist_then_a_sibling_fails  # type: ignore[method-assign]

    persisted = mgr.mark_consumed(
        "mine", chain_id="c1", exp=time.time() + 86400, ip="1.2.3.4", replacement='{"a": 1}'
    )

    assert persisted is True, (
        "a write that reached disk was reported as failed because another thread's failure was "
        "on the shared field; the caller then answers 503 for a durable consumption"
    )
    assert "mine" in mgr._consumed_jtis, (
        "the consumption was rolled back although its own write landed, so memory disagrees "
        "with the file"
    )
    assert "c1" in mgr._grace_replacements, (
        "the grace entry was stripped for a jti that IS on disk, which is the state the next "
        "start reads as a reuse and revokes the chain for"
    )
    assert state_file.exists(), "nothing was written, so the True above measures nothing"
    assert "mine" in state_file.read_text(
        encoding="utf-8"
    ), "the jti is not in the file, so this test is not measuring a write that landed"
    assert mgr.degraded_reason(), (
        "the sibling's failure vanished from the degraded mark, so this test is no longer "
        "reproducing the state the shared field would have been read in"
    )


def test_tr_u_16h_the_write_sequence_is_serialized_against_other_writers(tmp_path):
    """Mutate, write and roll back must be ONE sequence, not three separately-locked steps.

    With three steps a concurrent rotation can persist a snapshot that already holds this
    call's mutation. If this call's own write then fails and it rolls memory back, the jti it
    retired is on disk with no grace entry beside it -- the same harm the per-invocation result
    prevents, arriving from the other direction. So the lock must be held across the write, and
    that is asserted from inside ``_persist`` where the sequence is supposedly live.
    """
    mgr = RefreshStateManager(state_path=tmp_path / "rt.json")
    held: list[bool] = []
    real = mgr._persist

    def _spy() -> str:
        held.append(mgr._write_sequence_lock.locked())
        return real()

    mgr._persist = _spy  # type: ignore[method-assign]

    assert mgr.mark_consumed(
        "j", chain_id="c1", exp=time.time() + 86400, ip="1.2.3.4", replacement="{}"
    )
    mgr.revoke_chain("c2", exp=time.time() + 86400)

    assert held == [True, True], (
        "a writer persisted without holding the sequence lock, so another writer can snapshot "
        f"its half-applied mutation (observed {held})"
    )


def test_tr_u_16l_EVERY_revoke_chain_call_site_consumes_the_result(tmp_path):
    """The second invariant, also stated over every site rather than checked one at a time.

    ``revoke_chain`` reports whether the revocation reached disk, and a caller that announces a
    revoked chain on the strength of it must read that. Two rounds of review found this wired
    into one endpoint and not the next, so the check enumerates the call sites from the SOURCE:
    a bare expression statement calling it is a discarded result.
    """
    import ast
    import inspect

    from kiro_crew.dashboard.handlers import auth_refresh as ar

    tree = ast.parse(inspect.getsource(ar))
    discarded = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Expr):
            continue
        call = node.value
        if isinstance(call, ast.Await):
            call = call.value
        if not isinstance(call, ast.Call):
            continue
        text = ast.unparse(call)
        if "revoke_chain" in text:
            discarded.append((getattr(node, "lineno", 0), text[:80]))

    assert discarded == [], (
        "these call sites discard whether the revocation reached disk, so the endpoint can "
        f"report a revoked chain that the next restart accepts again: {discarded}"
    )


def test_tr_u_16k_EVERY_writer_holds_the_write_sequence_lock(tmp_path):
    """The invariant, stated over every writer rather than checked one site at a time.

    Three rounds of review found this module's rules applied at some call sites and not others.
    The rule here is that a method which mutates in-memory state and then persists holds
    ``_write_sequence_lock`` across both, so no other writer can snapshot a half-applied
    mutation. This test enumerates the writers from the SOURCE, so a method added later is
    covered without anybody remembering to extend a list.
    """
    import ast
    import inspect

    from kiro_crew.dashboard import refresh_tokens as rt

    tree = ast.parse(inspect.getsource(rt))
    offenders = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        body = ast.unparse(node)
        persists = any(
            isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and n.func.attr == "_persist"
            for n in ast.walk(node)
        )
        if persists and node.name != "_persist" and "_write_sequence_lock" not in body:
            offenders.append(node.name)

    assert offenders == [], (
        "these writers mutate and persist without the sequence lock, so a concurrent writer "
        f"can publish their half-applied mutation: {offenders}"
    )


def test_tr_u_16i_a_revocation_that_does_NOT_persist_is_reported_to_its_caller(
    tmp_path, monkeypatch
):
    """Logout is the one place a silent lost write is never looked at again.

    The degraded mark this sets gates validation in THIS process only, and it gates the very
    writes that would re-persist the record, so the restart an operator is told to perform loads
    a store that never saw the revocation and accepts the chain again. The caller has to be able
    to withhold its success, which it cannot do if this reports success either way.

    The revocation stays in memory on failure -- unlike a rotation there is no rollback, because
    undoing it would reopen the chain the caller asked to close.
    """
    from kiro_crew.dashboard import refresh_tokens as rt

    def _refused(_home):
        raise OSError(errno.EACCES, "staging directory is not writable")

    monkeypatch.setattr(rt, "auth_store_staging_dir", _refused)

    mgr = RefreshStateManager(state_path=tmp_path / "rt.json")
    persisted = mgr.revoke_chain("c1", exp=time.time() + 86400)

    assert persisted is False, (
        "the revocation was reported as stored while it existed only in memory, so logout "
        "answers success and the next start accepts the chain again"
    )
    assert mgr.is_chain_revoked("c1"), (
        "the revocation was dropped from memory as well, which reopens the chain the caller "
        "asked to close for the life of this process"
    )
    assert mgr.degraded_reason(), "the store did not degrade, so nothing fails closed either"


def test_tr_u_16j_a_revocation_that_lands_reports_success(tmp_path):
    """The other direction, so the flag measures persistence and not merely 'was called'."""
    state_file = tmp_path / "rt.json"
    mgr = RefreshStateManager(state_path=state_file)

    assert mgr.revoke_chain("c1", exp=time.time() + 86400) is True
    assert state_file.exists(), "nothing was written, so the True above measures nothing"
    assert "c1" in state_file.read_text(encoding="utf-8")


def test_tr_u_16e_a_consumption_that_lands_reports_success(tmp_path):
    """The other direction, so the flag measures persistence and not merely 'was called'."""
    state_file = tmp_path / "rt.json"
    mgr = RefreshStateManager(state_path=state_file)

    persisted = mgr.mark_consumed(
        "spent-jti", chain_id="c1", exp=time.time() + 86400, ip="1.2.3.4", replacement="{}"
    )

    assert persisted is True
    assert state_file.exists(), "nothing was written, so the True above measures nothing"


def test_tr_u_16c_a_later_successful_write_clears_the_degraded_mark(tmp_path, monkeypatch):
    """Degraded is a statement about the last write, not a latch."""
    from kiro_crew.dashboard import refresh_tokens as rt

    calls = {"n": 0}
    real = rt.auth_store_staging_dir

    def _first_call_fails(home):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError(errno.ENOTDIR, "staging directory is not usable")
        return real(home)

    monkeypatch.setattr(rt, "auth_store_staging_dir", _first_call_fails)

    state_file = tmp_path / "rt.json"
    mgr = RefreshStateManager(state_path=state_file)
    mgr.mark_consumed("a", chain_id="c1", exp=time.time() + 86400, ip="1.2.3.4", replacement="{}")
    assert mgr.degraded_reason(), "the first, failed write did not degrade the store"

    mgr.mark_consumed("b", chain_id="c1", exp=time.time() + 86400, ip="1.2.3.4", replacement="{}")
    assert mgr.degraded_reason() == "", (
        "the store stayed degraded after a write landed, so one transient failure would "
        "reject every refresh until a restart"
    )
    assert state_file.exists()


def test_tr_u_17_persistence_file_mode_0600(tmp_path: Path):
    state_file = tmp_path / "rt.json"
    mgr = RefreshStateManager(state_path=state_file)
    mgr.mark_consumed(
        "jti1", chain_id="c1", exp=time.time() + 86400, ip="1.2.3.4", replacement="{}"
    )
    # Mode is 0o600 (owner read+write only)
    assert state_file.stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(
    os.name == "nt",
    reason="injects the failure via platform_compat.os.chmod, which only "
    "restrict_to_owner's POSIX branch calls (Windows applies a DACL in-process)",
)
def test_a_failed_lockdown_still_persists_the_reuse_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A lockdown failure must not cost us the consumed-jti record.

    _persist passes restrict_on_error="warn" deliberately. Letting the OSError
    propagate would hit _persist's own outer OSError handler, which logs and
    returns WITHOUT writing -- so a read-only filesystem would silently drop the
    record and reuse detection would fail to fire for that jti after a restart
    (RFC-6819 5.2.2.3). A state file another local user can read is the lesser
    harm, so the write proceeds and warns.
    """
    state_file = tmp_path / "rt.json"
    mgr = RefreshStateManager(state_path=state_file)

    def _boom(*a, **kw):
        raise OSError("chmod denied (read-only filesystem)")

    monkeypatch.setattr("kiro_crew.platform_compat.os.chmod", _boom)
    mgr.mark_consumed(
        "jti1", chain_id="c1", exp=time.time() + 86400, ip="1.2.3.4", replacement="{}"
    )

    # Published despite the failed lockdown, and the record survives a reload.
    assert state_file.exists()
    assert RefreshStateManager(state_path=state_file).is_consumed("jti1") is True


def test_tr_i_17_corrupted_state_file_starts_empty(tmp_path: Path):
    """TR-I-17: corrupted state file is treated as empty rather than crashing.

    Renamed from test_TR_U_18 to match the spec naming — TR-I (integration)
    rather than TR-U (unit). Per review-bot finding (post 34).
    """
    state_file = tmp_path / "rt.json"
    state_file.write_text("not valid json {[")
    mgr = RefreshStateManager(state_path=state_file)
    # Should not raise; should treat as empty
    assert mgr.is_consumed("anything") is False


def test_tr_i_17a_malformed_exp_entry_is_skipped_not_fatal(tmp_path: Path):
    """A single entry with a bad `exp` (valid JSON, non-numeric) must not brick
    the store. float(exp) raises in the constructor's _load, so an unguarded
    coercion made _get_state() — and every /api/auth/refresh call — 500 until
    the file was hand-repaired. The bad entry is dropped; good ones survive."""
    import json

    state_file = tmp_path / "rt.json"
    good_exp = time.time() + 86400
    state_file.write_text(
        json.dumps(
            {
                "consumed_jtis": [
                    {"jti": "bad", "exp": "not-a-number"},
                    {"jti": "alsobad", "exp": None},
                    {"jti": "good", "exp": good_exp},
                ],
                "revoked_chains": [
                    {"chain_id": "badchain", "exp": "nope"},
                    {"chain_id": "goodchain", "exp": good_exp},
                ],
            }
        )
    )
    mgr = RefreshStateManager(state_path=state_file)  # must not raise
    assert mgr.is_consumed("good") is True
    assert mgr.is_consumed("bad") is False
    assert mgr.is_consumed("alsobad") is False
    assert mgr.is_chain_revoked("goodchain") is True
    assert mgr.is_chain_revoked("badchain") is False


def test_tr_u_18_concurrent_writers(tmp_path: Path):
    """TR-U-18: 10 threads each marking a unique jti — no data loss.

    Verifies the file-locked write path in RefreshStateManager.mark_consumed
    serializes correctly under concurrent access. Per spec (and review-bot
    finding post 34).
    """
    state_file = tmp_path / "rt.json"
    mgr = RefreshStateManager(state_path=state_file)

    def mark(i: int) -> None:
        mgr.mark_consumed(
            f"jti_{i}",
            chain_id="c1",
            exp=time.time() + 86400,
            ip="1.2.3.4",
            replacement="{}",
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        list(pool.map(mark, range(10)))

    # All 10 writes must be persisted — no lost updates.
    for i in range(10):
        assert mgr.is_consumed(f"jti_{i}") is True


# -- Multi-tab grace window (TR-U-20..22) ------------------------------------


def test_tr_u_20_grace_same_ip_returns_cached(isolated_state: RefreshStateManager):
    replacement = json.dumps({"refreshed_at": 123, "_access_token": "X"})
    isolated_state.mark_consumed(
        "jti1",
        chain_id="c1",
        exp=time.time() + 30 * 86400,
        ip="1.2.3.4",
        replacement=replacement,
    )
    cached = isolated_state.grace_replacement("c1", "jti1", "1.2.3.4")
    assert cached == replacement


def test_tr_u_21_grace_outside_window_returns_none(isolated_state: RefreshStateManager):
    isolated_state.mark_consumed(
        "jti1", chain_id="c1", exp=time.time() + 30 * 86400, ip="1.2.3.4", replacement="{}"
    )
    # Simulate request well after grace window
    future = time.time() + REFRESH_GRACE_SECS + 10
    cached = isolated_state.grace_replacement("c1", "jti1", "1.2.3.4", now=future)
    assert cached is None


def test_tr_u_22_grace_different_ip_returns_none(isolated_state: RefreshStateManager):
    isolated_state.mark_consumed(
        "jti1", chain_id="c1", exp=time.time() + 30 * 86400, ip="1.2.3.4", replacement="{}"
    )
    # Different source IP — could be theft, no grace
    cached = isolated_state.grace_replacement("c1", "jti1", "5.6.7.8")
    assert cached is None


def test_tr_u_22a_grace_accepts_only_chain_head(
    isolated_state: RefreshStateManager,
):
    """Chain-head-only grace: after rapid rotations jti1->jti2->jti3 on one
    chain, ONLY the most-recently-rotated jti (the chain head, jti3) may
    authenticate a same-IP in-window replay and be re-served its live
    replacement pair. Any OLDER rotated jti (jti1, jti2) is treated as token
    reuse and returns None so the caller revokes the chain — the undiluted
    RFC 6819 §5.2.2.3 theft signal chosen over a wider multi-jti grace history.
    """
    now = time.time()
    r1 = json.dumps({"refreshed_at": 1, "_access_token": "A1", "_refresh_token": "R1"})
    r2 = json.dumps({"refreshed_at": 2, "_access_token": "A2", "_refresh_token": "R2"})
    r3 = json.dumps({"refreshed_at": 3, "_access_token": "A3", "_refresh_token": "R3"})
    isolated_state.mark_consumed(
        "jti1", chain_id="c1", exp=now + 30 * 86400, ip="1.2.3.4", replacement=r1
    )
    isolated_state.mark_consumed(
        "jti2", chain_id="c1", exp=now + 30 * 86400, ip="1.2.3.4", replacement=r2
    )
    isolated_state.mark_consumed(
        "jti3", chain_id="c1", exp=now + 30 * 86400, ip="1.2.3.4", replacement=r3
    )

    # (a) The chain head (newest consumed jti) replays successfully, served its
    # own live replacement pair.
    assert isolated_state.grace_replacement("c1", "jti3", "1.2.3.4") == r3

    # (b) Older rotated jtis are NOT accepted -> None -> caller revokes
    # the chain (undiluted reuse signal).
    assert isolated_state.grace_replacement("c1", "jti1", "1.2.3.4") is None
    assert isolated_state.grace_replacement("c1", "jti2", "1.2.3.4") is None

    # IP mismatch on the head is still refused (theft posture unchanged).
    assert isolated_state.grace_replacement("c1", "jti3", "9.9.9.9") is None

    # Beyond the grace window even the head stops replaying.
    future = now + REFRESH_GRACE_SECS + 5
    assert isolated_state.grace_replacement("c1", "jti3", "1.2.3.4", now=future) is None


def test_tr_u_22a2_older_rotated_jti_triggers_reuse_not_replay(
    isolated_state: RefreshStateManager,
):
    """A stale rotated jti triggers reuse, not replay, under chain-head-only grace.

    Model the real handler contract: consuming jtiN records a replacement
    carrying the NEXT minted jti (the token the client presents next). After
    jti1->jti2->jti3->jti4 (jti4 == current live head, not yet consumed), ONLY
    the head jti (jti3, the last consumed) may replay, and it is served the
    live jti4 pair. Every OLDER consumed jti (jti1, jti2) returns None so the
    handler revokes the chain — an attacker replaying a stale captured jti
    cannot resolve to a live session inside the window, and the served pair
    is always the live head (never an already-consumed token).
    """
    now = time.time()
    for cur, nxt in (("jti1", "jti2"), ("jti2", "jti3"), ("jti3", "jti4")):
        isolated_state.mark_consumed(
            cur,
            chain_id="c1",
            exp=now + 30 * 86400,
            ip="1.2.3.4",
            replacement=json.dumps({"_refresh_token": nxt}),
        )

    # Only the head (jti3, last consumed) replays; it is served the live jti4.
    served = isolated_state.grace_replacement("c1", "jti3", "1.2.3.4")
    assert served is not None
    assert json.loads(served)["_refresh_token"] == "jti4"

    # Older consumed jtis are rejected -> reuse signal (chain revocation).
    assert isolated_state.grace_replacement("c1", "jti1", "1.2.3.4") is None
    assert isolated_state.grace_replacement("c1", "jti2", "1.2.3.4") is None


def test_tr_u_22b_single_refresh_race_still_absorbed(
    isolated_state: RefreshStateManager,
):
    """The original false-revocation bug fix still holds under chain-head-only.

    A single tab whose refresh POST is duplicated (network retry / double
    fire) presents the SAME just-consumed head jti twice. The duplicate must
    be recognised as a benign race and re-served the same replacement pair —
    NOT revoked. Only the head is retained, so this single-refresh race (the
    primary bug this mechanism targets) is unaffected by the tightening, and
    re-serving stays idempotent.
    """
    now = time.time()
    head = json.dumps({"refreshed_at": 1, "_access_token": "A", "_refresh_token": "R"})
    isolated_state.mark_consumed(
        "jtiH", chain_id="c1", exp=now + 30 * 86400, ip="1.2.3.4", replacement=head
    )

    # First replay of the just-consumed head: served the replacement (no revoke).
    assert isolated_state.grace_replacement("c1", "jtiH", "1.2.3.4") == head
    # Idempotent: a second duplicate within the window is served the same pair.
    assert isolated_state.grace_replacement("c1", "jtiH", "1.2.3.4") == head


def test_tr_u_22c_grace_isolated_per_chain(isolated_state: RefreshStateManager):
    """A jti from one chain must never resolve under a different chain_id."""
    now = time.time()
    isolated_state.mark_consumed(
        "jtiA", chain_id="cA", exp=now + 30 * 86400, ip="1.2.3.4", replacement="A"
    )
    isolated_state.mark_consumed(
        "jtiB", chain_id="cB", exp=now + 30 * 86400, ip="1.2.3.4", replacement="B"
    )
    assert isolated_state.grace_replacement("cA", "jtiA", "1.2.3.4") == "A"
    assert isolated_state.grace_replacement("cB", "jtiA", "1.2.3.4") is None


# -- Cookie name helper -------------------------------------------------------


def test_refresh_cookie_name_per_port():
    """Mirrors the existing access cookie's per-port pattern."""
    assert refresh_cookie_name(7777) == "mc_refresh_7777"
    assert refresh_cookie_name("5555") == "mc_refresh_5555"


# -- Foreign-port cookie pruning (cookie-jar overflow) ------------


def test_foreign_port_cookies_selects_other_ports_with_matching_paths():
    """Other-port access/refresh cookies are returned with the path each was
    set with (access="/", refresh="/api/auth") so a max_age=0 Set-Cookie
    actually deletes them (cookie deletion is path-sensitive)."""
    jar = [
        "mc_token_7777",
        "mc_refresh_7777",
        "mc_token_5599",
        "mc_refresh_5599",
        "mc_token_6821",
    ]
    stale = foreign_port_cookies(jar, 7777)
    assert set(stale) == {
        ("mc_token_5599", "/"),
        ("mc_refresh_5599", "/api/auth"),
        ("mc_token_6821", "/"),
    }


def test_foreign_port_cookies_preserves_current_port():
    """The current port's own pair must never be expired."""
    stale = foreign_port_cookies(["mc_token_7777", "mc_refresh_7777"], 7777)
    assert stale == []
    # Current port passed as int or str resolves identically.
    assert foreign_port_cookies(["mc_token_7777"], "7777") == []


def test_foreign_port_cookies_ignores_non_port_names():
    """Legacy 'mc_token' (no suffix), non-digit suffixes, and unrelated
    cookies must be left untouched — only digit-suffixed per-port names
    are pruned."""
    jar = [
        "mc_token",  # legacy, pre-per-port
        "mc_token_abc",  # non-digit suffix
        "session",  # unrelated
        "mc_refresh_",  # empty suffix
        "mc_token_5599",  # genuine other port -> only this one
    ]
    stale = foreign_port_cookies(jar, 7777)
    assert stale == [("mc_token_5599", "/")]


def test_cookie_jar_needs_pruning_threshold():
    """The size gate is False for a small jar (live gateways coexist) and True
    once the approximate Cookie header size crosses the threshold."""
    from kiro_crew.dashboard.refresh_tokens import COOKIE_JAR_PRUNE_THRESHOLD_BYTES

    small = {"mc_token_7777": "abc", "mc_refresh_7777": "def"}
    assert cookie_jar_needs_pruning(small) is False

    # One oversized value pushes the jar past the threshold.
    big = {"mc_token_7777": "x" * (COOKIE_JAR_PRUNE_THRESHOLD_BYTES + 1)}
    assert cookie_jar_needs_pruning(big) is True

    assert cookie_jar_needs_pruning({}) is False


# -- Atomic write under crash (TR-U-19) — best-effort smoke test --------------


def test_tr_u_19_atomic_write_no_partial_state(tmp_path: Path):
    """Concurrent writes don't produce a partial file readable as truncated state."""
    state_file = tmp_path / "rt.json"
    mgr = RefreshStateManager(state_path=state_file)
    for i in range(100):
        mgr.mark_consumed(
            f"jti{i}",
            chain_id="c1",
            exp=time.time() + 86400,
            ip="1.2.3.4",
            replacement="{}",
        )
    # File should always parse cleanly (atomic-rename pattern)
    raw = state_file.read_text(encoding="utf-8")
    data = json.loads(raw)  # no JSONDecodeError
    assert len(data["consumed_jtis"]) == 100


# -- Logout endpoint (TR-U-23..24) -------------------------------------------


def test_tr_u_23_logout_revokes_chain_and_clears_cookies(
    isolated_state: RefreshStateManager,
):
    """POST /api/auth/logout must revoke the refresh chain AND clear both
    cookies, so a stolen refresh cookie cannot survive logout.
    """
    from unittest.mock import MagicMock

    from aiohttp import web

    from kiro_crew.dashboard.handlers import auth_refresh as ar

    # Mint a real refresh token so validate_refresh_token accepts it
    token, chain_id, _jti, _exp = generate_refresh_token("alice", family="fam")
    cookie_name = refresh_cookie_name(7777)

    request = MagicMock(spec=web.Request)
    request.app = {"port": 7777, "allowed_origins": set()}
    request.cookies = {cookie_name: token}
    request.headers = {"Origin": "http://localhost:7777", "Host": "localhost:7777"}
    request.scheme = "http"
    request.host = "localhost:7777"
    request.remote = "127.0.0.1"

    # check_origin must accept loopback — patch it tight to True
    with patch("kiro_crew.dashboard.handlers.auth_refresh.check_origin", return_value=True):
        import asyncio

        resp = asyncio.run(ar.api_auth_logout(request))

    # Chain revoked
    assert isolated_state.is_chain_revoked(chain_id) is True

    # Both cookies cleared on the response (max_age=0, stored as string by SimpleCookie)
    assert "mc_refresh_7777" in resp.cookies
    assert "mc_token_7777" in resp.cookies
    assert int(resp.cookies["mc_refresh_7777"]["max-age"]) == 0
    assert int(resp.cookies["mc_token_7777"]["max-age"]) == 0


def test_tr_u_24_logout_without_cookie_still_clears(
    isolated_state: RefreshStateManager,
):
    """POST /api/auth/logout with no refresh cookie must still clear cookies
    (user intent is 'log me out') and respond 200, not 401. The lack of a
    refresh cookie just means there's no chain to revoke.
    """
    from unittest.mock import MagicMock

    from aiohttp import web

    from kiro_crew.dashboard.handlers import auth_refresh as ar

    request = MagicMock(spec=web.Request)
    request.app = {"port": 7777, "allowed_origins": set()}
    request.cookies = {}  # no refresh cookie
    request.headers = {"Origin": "http://localhost:7777", "Host": "localhost:7777"}
    request.scheme = "http"
    request.host = "localhost:7777"
    request.remote = "127.0.0.1"

    with patch("kiro_crew.dashboard.handlers.auth_refresh.check_origin", return_value=True):
        import asyncio

        resp = asyncio.run(ar.api_auth_logout(request))

    assert resp.status == 200
    # Both cookies still cleared
    assert "mc_refresh_7777" in resp.cookies
    assert "mc_token_7777" in resp.cookies
    assert int(resp.cookies["mc_refresh_7777"]["max-age"]) == 0
    assert int(resp.cookies["mc_token_7777"]["max-age"]) == 0


# -- Conditional Secure flag (TR-U-25) ---------------------------------------


def test_tr_u_25_secure_flag_only_on_https():
    """Cookies must set Secure=True only when the request is HTTPS. Localhost
    HTTP must not set it (browser would refuse to send it back). Per the security reviewer
    finding #5 on. Forward-compatible for KiroCrew OSS behind
    a real HTTPS reverse proxy.
    """
    from unittest.mock import MagicMock

    from aiohttp import web

    from kiro_crew.dashboard.handlers import auth_refresh as ar

    # HTTP request: Secure should NOT be set
    http_resp = web.Response()
    http_req = MagicMock(spec=web.Request)
    http_req.app = {"port": 7777}
    http_req.scheme = "http"
    http_req.host = "localhost:7777"
    http_req.headers = {}
    http_req.remote = "127.0.0.1"
    ar._set_access_cookie(http_resp, http_req, "tok", time.time() + 3600)
    ar._set_refresh_cookie(http_resp, http_req, "rt", time.time() + 86400)
    # SimpleCookie morsel: 'secure' attr is "" (empty string) when unset, truthy when set
    assert not http_resp.cookies["mc_token_7777"]["secure"]
    assert not http_resp.cookies["mc_refresh_7777"]["secure"]

    # HTTPS request: Secure MUST be set on both cookies
    https_resp = web.Response()
    https_req = MagicMock(spec=web.Request)
    https_req.app = {"port": 443}
    https_req.scheme = "https"
    https_req.host = "kirocrew.example.com"
    https_req.headers = {}
    https_req.remote = "127.0.0.1"
    ar._set_access_cookie(https_resp, https_req, "tok", time.time() + 3600)
    ar._set_refresh_cookie(https_resp, https_req, "rt", time.time() + 86400)
    assert https_resp.cookies["mc_token_443"]["secure"]
    assert https_resp.cookies["mc_refresh_443"]["secure"]


def test_tr_u_25b_secure_flag_via_forwarded_proto_over_tunnel():
    """Behind a TLS-terminating tunnel/proxy the gateway sees plain HTTP on
    loopback but the browser connection is HTTPS. X-Forwarded-Proto=https from
    a loopback peer MUST cause Secure=True — otherwise the wss:// dashboard
    WebSocket is denied the cookie and the dashboard flaps online/offline. A
    spoofed header from a NON-loopback peer must NOT flip Secure on.
    """
    from unittest.mock import MagicMock

    from aiohttp import web

    from kiro_crew.dashboard.handlers import auth_refresh as ar

    # Tunnel: scheme=http on loopback, XFP=https -> Secure MUST be set
    tun_resp = web.Response()
    tun_req = MagicMock(spec=web.Request)
    tun_req.app = {"port": 7777}
    tun_req.scheme = "http"
    tun_req.host = "kirocrew.example.com"
    tun_req.headers = {"X-Forwarded-Proto": "https"}
    tun_req.remote = "127.0.0.1"
    ar._set_access_cookie(tun_resp, tun_req, "tok", time.time() + 3600)
    ar._set_refresh_cookie(tun_resp, tun_req, "rt", time.time() + 86400)
    assert tun_resp.cookies["mc_token_7777"]["secure"]
    assert tun_resp.cookies["mc_refresh_7777"]["secure"]

    # Spoofed XFP from a non-loopback peer -> Secure MUST NOT be set
    spoof_resp = web.Response()
    spoof_req = MagicMock(spec=web.Request)
    spoof_req.app = {"port": 7777}
    spoof_req.scheme = "http"
    spoof_req.host = "localhost:7777"
    spoof_req.headers = {"X-Forwarded-Proto": "https"}
    spoof_req.remote = "10.0.0.5"
    ar._set_access_cookie(spoof_resp, spoof_req, "tok", time.time() + 3600)
    assert not spoof_resp.cookies["mc_token_7777"]["secure"]


# -- Cookie path scope (TR-U-26) ---------------------------------------------


def test_tr_u_26_refresh_cookie_path_covers_logout():
    """The refresh cookie's Path attribute MUST cover /api/auth/logout.

    Otherwise the cookie is scoped Path=/api/auth/refresh,
    so browsers/curl don't send it to /api/auth/logout (path prefix doesn't match).
    Logout silently no-opped: server saw 'no_cookie', returned 200 logged_out:true,
    but never called revoke_chain. A subsequent refresh on the same cookie still
    succeeded because the chain was alive.

    This regression test asserts the cookie's Path is "/api/auth" (covers BOTH
    /refresh AND /logout) and verifies a concrete RFC 6265 path-match for /logout.
    """
    from unittest.mock import MagicMock

    from aiohttp import web

    from kiro_crew.dashboard import refresh_tokens
    from kiro_crew.dashboard.handlers import auth_refresh as ar

    # The constant itself must scope to /api/auth (one segment broader than
    # /api/auth/refresh) so /api/auth/logout is included.
    assert refresh_tokens.REFRESH_COOKIE_PATH == "/api/auth", (
        f"Refresh cookie path must be '/api/auth' to cover both refresh and "
        f"logout endpoints. Got: {refresh_tokens.REFRESH_COOKIE_PATH!r}"
    )

    # Concrete check: when we set the cookie, the Path morsel must match
    # /api/auth/logout per RFC 6265 §5.1.4 (request path starts with cookie path
    # AND next char is "/" or end-of-path).
    resp = web.Response()
    req = MagicMock(spec=web.Request)
    req.app = {"port": 7777}
    req.scheme = "http"
    req.host = "localhost:7777"
    ar._set_refresh_cookie(resp, req, "rt", time.time() + 86400)
    cookie_path = resp.cookies["mc_refresh_7777"]["path"]
    assert (
        cookie_path == "/api/auth"
    ), f"Cookie Path attribute must be '/api/auth'. Got: {cookie_path!r}"

    # RFC 6265 path-match: cookie path "/api/auth" matches BOTH
    # request-paths "/api/auth/refresh" AND "/api/auth/logout".
    for request_path in ("/api/auth/refresh", "/api/auth/logout", "/api/auth/me"):
        assert request_path.startswith(cookie_path), (
            f"path-match failed: cookie path {cookie_path!r} does not cover " f"{request_path!r}"
        )
        # Next char after the cookie path prefix must be "/" or end-of-string
        rest = request_path[len(cookie_path) :]
        assert rest == "" or rest.startswith("/"), (
            f"RFC 6265 §5.1.4 path-match: cookie path {cookie_path!r} prefix "
            f"of {request_path!r} but not a path boundary"
        )

    # Negative: cookie must NOT leak to unrelated paths
    for request_path in ("/api/chat", "/dashboard", "/"):
        is_match = request_path.startswith(cookie_path) and (
            request_path[len(cookie_path) :] == ""
            or request_path[len(cookie_path) :].startswith("/")
        )
        assert not is_match, f"Cookie path {cookie_path!r} unexpectedly leaks to {request_path!r}"


# -- Per-session access-cookie revocation on logout (CWE-613) ----------------


def test_tr_u_27_logout_revokes_access_cookie(tmp_path, monkeypatch):
    """Reproduces the pentest finding: after POST /api/auth/logout, replaying
    the saved access cookie must be REJECTED (was 200 = still valid before the
    fix). Closes CWE-613 for the self-contained access token.
    """
    import asyncio
    from unittest.mock import MagicMock

    from aiohttp import web

    import kiro_crew.dashboard.revocation_gen as rg
    import kiro_crew.dashboard.token_auth as ta
    from kiro_crew.dashboard.handlers import auth_refresh as ar
    from kiro_crew.dashboard.token_auth import generate_token, validate_token

    # Isolate BOTH the refresh store and the token_auth revoked-nonce store to
    # tmp dirs so nothing touches the real ~/.kirocrew.
    monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: tmp_path)
    monkeypatch.setattr(rg, "_gen", 0)
    monkeypatch.setattr(ta, "_revoked_store_singleton", None)
    refresh_state = RefreshStateManager(state_path=tmp_path / "refresh_chains.json")

    # Establish a session: a real access cookie + a real refresh cookie.
    access_token = generate_token("alice", ttl_seconds=MAX_REFRESH_TTL_SECS)
    refresh_token, chain_id, _jti, _exp = generate_refresh_token("alice", family="fam")

    # Cookie is valid BEFORE logout (the pentest "confirm valid" step).
    assert validate_token(access_token, use_session_exp=True)[0] is True

    request = MagicMock(spec=web.Request)
    request.app = {"port": 7777, "allowed_origins": set()}
    request.cookies = {
        "mc_token_7777": access_token,
        refresh_cookie_name(7777): refresh_token,
    }
    request.headers = {"Origin": "http://localhost:7777", "Host": "localhost:7777"}
    request.scheme = "http"
    request.host = "localhost:7777"
    request.remote = "127.0.0.1"

    with (
        patch("kiro_crew.dashboard.refresh_tokens._state_singleton", refresh_state),
        patch("kiro_crew.dashboard.handlers.auth_refresh.check_origin", return_value=True),
    ):
        resp = asyncio.run(ar.api_auth_logout(request))

    assert resp.status == 200
    # Refresh chain revoked (pre-existing behaviour) ...
    assert refresh_state.is_chain_revoked(chain_id) is True
    # ... AND the access cookie is now rejected on replay (the fix).
    ok, _uid, reason = validate_token(access_token, use_session_exp=True)
    assert ok is False
    assert reason == "session revoked"


# -- Refresh endpoint trims the shared cookie jar ----------------


def test_refresh_expires_foreign_port_cookies_keeps_current(
    isolated_state: RefreshStateManager,
):
    """POST /api/auth/refresh must expire other-port mc_token_*/mc_refresh_*
    cookies (max_age=0 with the matching path) until the shared 127.0.0.1 jar
    is back under the threshold, while re-setting the CURRENT port's pair with
    a live TTL.
    Without this the per-port cookies accumulate until the Cookie header
    exceeds aiohttp's max_field_size and every request 400s (LineTooLong).
    """
    import asyncio
    from unittest.mock import MagicMock

    from aiohttp import web

    from kiro_crew.dashboard.handlers import auth_refresh as ar

    token, _chain_id, _jti, _exp = generate_refresh_token("alice", family="fam")

    request = MagicMock(spec=web.Request)
    request.app = {"port": 7777, "allowed_origins": set()}
    request.cookies = {
        refresh_cookie_name(7777): token,
        # Stale pairs left by gateways on other ports, sized so the whole jar
        # exceeds COOKIE_JAR_PRUNE_THRESHOLD_BYTES and the size gate fires.
        "mc_token_5599": "x" * 2500,
        "mc_refresh_5599": "y" * 2500,
        "mc_token_6821": "z" * 2500,
    }
    request.headers = {"Origin": "http://localhost:7777", "Host": "localhost:7777"}
    request.scheme = "http"
    request.host = "localhost:7777"
    request.remote = "127.0.0.1"

    with (
        patch("kiro_crew.dashboard.handlers.auth_refresh.check_origin", return_value=True),
        patch("kiro_crew.dashboard.handlers.auth_refresh._rate_limited", return_value=False),
    ):
        resp = asyncio.run(ar.api_auth_refresh(request))

    assert resp.status == 200
    # Current port's pair re-issued with a live TTL (not expired).
    assert int(resp.cookies["mc_token_7777"]["max-age"]) > 0
    assert int(resp.cookies["mc_refresh_7777"]["max-age"]) > 0
    # Foreign-port cookies expired with the path each was set with.
    assert int(resp.cookies["mc_token_5599"]["max-age"]) == 0
    assert resp.cookies["mc_token_5599"]["path"] == "/"
    assert int(resp.cookies["mc_refresh_5599"]["max-age"]) == 0
    assert resp.cookies["mc_refresh_5599"]["path"] == "/api/auth"
    # Dropping 5599 already brings the jar under the threshold, so 6821 stays.
    assert "mc_token_6821" not in resp.cookies


def test_refresh_leaves_small_jar_untouched(
    isolated_state: RefreshStateManager,
):
    """With a small cookie jar (e.g. two live gateways sharing a browser), the
    refresh endpoint must NOT expire the other port's cookies — pruning only
    fires once the jar approaches the header limit."""
    import asyncio
    from unittest.mock import MagicMock

    from aiohttp import web

    from kiro_crew.dashboard.handlers import auth_refresh as ar

    token, _chain_id, _jti, _exp = generate_refresh_token("alice", family="fam")

    request = MagicMock(spec=web.Request)
    request.app = {"port": 7777, "allowed_origins": set()}
    request.cookies = {
        refresh_cookie_name(7777): token,
        # A second LIVE gateway's cookies — small jar, must be preserved.
        "mc_token_6821": "small",
        "mc_refresh_6821": "small",
    }
    request.headers = {"Origin": "http://localhost:7777", "Host": "localhost:7777"}
    request.scheme = "http"
    request.host = "localhost:7777"
    request.remote = "127.0.0.1"

    with (
        patch("kiro_crew.dashboard.handlers.auth_refresh.check_origin", return_value=True),
        patch("kiro_crew.dashboard.handlers.auth_refresh._rate_limited", return_value=False),
    ):
        resp = asyncio.run(ar.api_auth_refresh(request))

    assert resp.status == 200
    # The other live gateway's cookies were not touched (no expiry Set-Cookie).
    assert "mc_token_6821" not in resp.cookies
    assert "mc_refresh_6821" not in resp.cookies


# -- Global revocation generation (TR-U-28..31) --------------------------------
#
# `kirocrew logout` (revoke_all_sessions) bumps the persisted revocation
# generation; refresh-token validation rejects any token carrying a lower gen,
# mirroring the access-cookie semantics — the counter is authoritative over
# BOTH cookie types.


@pytest.fixture()
def isolated_gen(tmp_path: Path, monkeypatch):
    """Pin the revocation generation to 0 and isolate its persistence file.

    Yields the revocation_gen module so tests can bump/inspect the counter.
    """
    import kiro_crew.dashboard.revocation_gen as rg

    monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: tmp_path)
    monkeypatch.setattr(rg, "_gen", 0)
    yield rg


def test_tr_u_28_revoke_all_sessions_kills_refresh_token(
    isolated_gen, isolated_state: RefreshStateManager, monkeypatch
):
    """A refresh token minted before `kirocrew logout` must be rejected.

    revoke_all_sessions() bumps the persisted revocation generation; the
    pre-logout refresh token carries the old gen and validation rejects it
    with reason "session revoked" — the same semantics as the access cookie.
    """
    import kiro_crew.dashboard.token_auth as ta
    from kiro_crew.dashboard.token_auth import revoke_all_sessions

    # Fresh revoked-nonce store bound to this test's tmp config_dir.
    monkeypatch.setattr(ta, "_revoked_store_singleton", None)

    token, chain_id, _jti, exp = generate_refresh_token("alice", family="fam")
    valid_before, _, _, _, _, _ = validate_refresh_token(token)
    assert valid_before is True

    revoke_all_sessions()  # operator `kirocrew logout`

    valid, user, reason, decoded_chain, _jti2, decoded_exp = validate_refresh_token(token)
    assert valid is False
    assert reason == "session revoked"
    # Identity/claims still surfaced for audit, mirroring the other deny paths.
    assert user == "alice"
    assert decoded_chain == chain_id
    assert decoded_exp == exp


def test_tr_u_29_refresh_token_minted_after_bump_validates(
    isolated_gen, isolated_state: RefreshStateManager, monkeypatch
):
    """A refresh token minted AFTER the bump embeds the new gen and validates."""
    import kiro_crew.dashboard.token_auth as ta
    from kiro_crew.dashboard.token_auth import revoke_all_sessions

    monkeypatch.setattr(ta, "_revoked_store_singleton", None)

    revoke_all_sessions()
    token, _chain_id, _jti, _exp = generate_refresh_token("alice", family="fam")
    valid, user, reason, _cid, _j, _e = validate_refresh_token(token)
    assert valid is True
    assert user == "alice"
    assert reason == ""


def test_tr_u_30_legacy_payload_without_gen_fails_closed(
    isolated_gen, isolated_state: RefreshStateManager
):
    """A pre-gen-claim refresh token is valid at gen 0, rejected once gen > 0.

    Tokens minted before the gen claim existed default to gen 0, so they are
    rejected once any logout has ever bumped the counter — the deliberate
    fail-closed posture. On installs that never ran a logout (gen still 0),
    legacy tokens keep validating.
    """
    import kiro_crew.dashboard.refresh_tokens as rt

    now = time.time()
    legacy_payload = {
        "sub": "alice",
        "kind": "refresh",
        "chain_id": "abc123def456",
        "jti": "a" * 24,
        "iat": now,
        "session_exp": now + 3600,
        # no "gen" claim — pre-upgrade token. A family keeps this test on the gen
        # check: a real token this old has none, and is refused for that first.
        "family": "fam",
    }
    raw = json.dumps(legacy_payload, separators=(",", ":")).encode()
    token = f"{rt._b64url_encode(raw)}.{rt._sign(raw)}"

    valid_at_zero, _, reason_zero, _, _, _ = validate_refresh_token(token)
    assert valid_at_zero is True, f"legacy token should validate at gen 0: {reason_zero}"

    isolated_gen.bump_revocation_gen()

    valid_after, _, reason_after, _, _, _ = validate_refresh_token(token)
    assert valid_after is False
    assert reason_after == "session revoked"


def test_tr_u_31_refresh_endpoint_rejects_pre_logout_cookie(
    isolated_gen, isolated_state: RefreshStateManager, monkeypatch
):
    """POST /api/auth/refresh with a pre-logout refresh cookie must 401.

    End-to-end at the handler level: after revoke_all_sessions() the browser's
    saved `mc_refresh_<port>` cookie cannot mint a fresh access cookie.
    """
    import asyncio
    from unittest.mock import MagicMock

    from aiohttp import web

    import kiro_crew.dashboard.token_auth as ta
    from kiro_crew.dashboard.handlers import auth_refresh as ar
    from kiro_crew.dashboard.token_auth import revoke_all_sessions

    monkeypatch.setattr(ta, "_revoked_store_singleton", None)

    token, _chain_id, _jti, _exp = generate_refresh_token("alice", family="fam")
    revoke_all_sessions()

    request = MagicMock(spec=web.Request)
    request.app = {"port": 7777, "allowed_origins": set()}
    request.cookies = {refresh_cookie_name(7777): token}
    request.headers = {"Origin": "http://localhost:7777", "Host": "localhost:7777"}
    request.scheme = "http"
    request.host = "localhost:7777"
    request.remote = "127.0.0.1"

    with (
        patch("kiro_crew.dashboard.handlers.auth_refresh.check_origin", return_value=True),
        patch("kiro_crew.dashboard.handlers.auth_refresh._rate_limited", return_value=False),
    ):
        resp = asyncio.run(ar.api_auth_refresh(request))

    assert resp.status == 401


def test_tr_u_32_failed_gen_load_is_not_memoized(monkeypatch):
    """A transient counter read failure must not permanently un-revoke sessions.

    If the first disk read fails, current_revocation_gen() answers 0 for that
    call but leaves the memo unset, so the next call retries and picks up the
    real persisted counter — a startup read glitch on a host whose counter is
    above 0 cannot pin the process at gen 0 for its lifetime.
    """
    import kiro_crew.dashboard.revocation_gen as rg

    monkeypatch.setattr(rg, "_gen", None)
    loads = iter([None, 7])  # first read fails, retry succeeds
    monkeypatch.setattr(rg, "_load_revocation_gen_or_none", lambda: next(loads))

    assert rg.current_revocation_gen() == 0  # failure degrades to 0 for this call
    assert rg.current_revocation_gen() == 7  # retried — the failure was not memoized
    assert rg.current_revocation_gen() == 7  # success IS memoized (iterator not consumed)


def test_tr_u_33_validator_fails_closed_when_counter_unreadable(
    isolated_gen, isolated_state: RefreshStateManager, monkeypatch
):
    """An unreadable revocation counter must REJECT, never accept.

    If the persisted counter cannot be read, a token cannot be proven
    un-revoked — degrading to gen 0 would authenticate sessions the operator
    revoked. Both the refresh and access validators reject with
    "revocation state unavailable"; the next validation retries the read.
    """
    from kiro_crew.dashboard.token_auth import generate_token, validate_token

    refresh_token, _cid, _jti, _exp = generate_refresh_token(
        "alice", family="fam"
    )  # minted at gen 0
    access_token = generate_token("alice", ttl_seconds=3600)

    import kiro_crew.dashboard.revocation_gen as rg

    monkeypatch.setattr(rg, "_gen", None)
    monkeypatch.setattr(rg, "_load_revocation_gen_or_none", lambda: None)

    valid_r, _, reason_r, _, _, _ = validate_refresh_token(refresh_token)
    assert valid_r is False
    assert reason_r == "revocation state unavailable"

    valid_a, _, reason_a = validate_token(access_token, use_session_exp=True)
    assert valid_a is False
    assert reason_a == "revocation state unavailable"


def test_tr_u_34_bump_refuses_unreadable_base(monkeypatch):
    """bump_revocation_gen must not bump from an assumed base.

    Reading the persisted counter failed: bumping from 0 could persist a LOWER
    value than on disk (e.g. 5 -> 1), resurrecting revoked sessions after a
    restart. The bump refuses with OSError instead.
    """
    import kiro_crew.dashboard.revocation_gen as rg

    monkeypatch.setattr(rg, "_gen", None)
    monkeypatch.setattr(rg, "_load_revocation_gen_or_none", lambda: None)

    with pytest.raises(OSError):
        rg.bump_revocation_gen()


def test_tr_u_35_bump_persist_failure_leaves_counter_unchanged(tmp_path: Path, monkeypatch):
    """A failed counter WRITE raises and leaves the generation UNCHANGED.

    The in-memory value is published only after the atomic replace succeeds:
    a token minted with an unpersisted generation would be reloaded lower
    after restart and outlive a later successful logout, so a failed persist
    must not advance what mints observe.
    """
    import kiro_crew.dashboard.revocation_gen as rg

    # Point config_dir at a FILE so the mkdir(parents=True) in the persist
    # path raises — a deterministic write failure confined to tmp_path.
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: blocker)
    monkeypatch.setattr(rg, "_gen", 3)

    with pytest.raises(OSError):
        rg.bump_revocation_gen()

    # Counter unchanged — no mint can observe a generation that is not durable.
    assert rg.current_revocation_gen() == 3


@pytest.mark.parametrize("contents", ["", "not-an-integer"])
def test_tr_u_36_unreadable_counter_file_logs_recovery(
    tmp_path: Path, monkeypatch, caplog, contents: str
):
    """An empty or malformed counter is unreadable and explains recovery.

    Interpreting either form as 0 would resurrect every revoked session on the
    next boot. The loader reports it unreadable, explains the reset cost, and
    validators reject until the state is repaired.
    """
    import kiro_crew.dashboard.revocation_gen as rg

    monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: tmp_path)
    counter = tmp_path / rg._REVOCATION_FILE
    counter.write_text(contents, encoding="utf-8")
    monkeypatch.setattr(rg, "_gen", None)

    with caplog.at_level("WARNING", logger=rg.__name__):
        assert rg._load_revocation_gen_or_none() is None

    assert str(counter) in caplog.text
    assert "delete only" in caplog.text
    assert "re-enables unexpired sessions revoked by kirocrew logout" in caplog.text

    token, _cid, _jti, _exp = generate_refresh_token(
        "alice", family="fam"
    )  # mint degrades to gen 0
    valid, _, reason, _, _, _ = validate_refresh_token(token)
    assert valid is False
    assert reason == "revocation state unavailable"


def test_tr_u_37_bump_persists_atomically(tmp_path: Path, monkeypatch):
    """The bump lands via same-directory tmp + os.replace: the on-disk file
    always carries a complete value and no tmp residue is left behind."""
    import kiro_crew.dashboard.revocation_gen as rg

    monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: tmp_path)
    monkeypatch.setattr(rg, "_gen", None)

    assert rg.bump_revocation_gen() == 1
    assert rg.bump_revocation_gen() == 2

    p = tmp_path / rg._REVOCATION_FILE
    assert p.read_text(encoding="utf-8") == "2"
    leftovers = [f.name for f in tmp_path.iterdir() if f.name != rg._REVOCATION_FILE]
    assert leftovers == []


def test_tr_u_16m_a_record_is_not_reported_persisted_until_its_NAME_is_durable(
    tmp_path: Path, monkeypatch
):
    """A rotation is published on this return, so it must mean the record survives a crash.

    ``atomic_write`` forces the file's DATA; the name that reaches it lives in the parent
    directory, and until that is synced ``os.replace`` can return and still be lost. The
    caller has already handed the client a replacement pair by then, so a store that reports
    success here without the directory sync leaves the burned refresh token spendable again
    after an unclean shutdown -- the exact single-use guarantee this module exists to hold.
    """
    import kiro_crew.dashboard.refresh_tokens as rt

    state_file = tmp_path / "rt.json"
    mgr = rt.RefreshStateManager(state_path=state_file)

    # The positive half first: a healthy write reports success AND is durable.
    synced: list[str] = []
    monkeypatch.setattr(rt, "fsync_dir", lambda p, **kw: synced.append(str(p)))
    assert mgr.mark_consumed(
        "jti-ok", chain_id="c1", exp=time.time() + 86400, ip="1.2.3.4", replacement="{}"
    ), "a healthy write must still report success"
    assert mgr.degraded_reason() == "", "a healthy write must not degrade the store"
    assert synced == [str(state_file.parent)], (
        "the state file's own parent directory was not synced after the rename, so the "
        f"record's name is not durable; synced={synced}"
    )

    # And the discriminating half: the sync fails, so this call must NOT report success.
    def _boom(path, **kw):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(rt, "fsync_dir", _boom)
    ok = mgr.mark_consumed(
        "jti-lost", chain_id="c1", exp=time.time() + 86400, ip="1.2.3.4", replacement="{}"
    )
    assert not ok, (
        "the directory sync failed, so the record may not survive a crash -- reporting "
        "success here publishes a rotated pair against a token that stays spendable"
    )
    assert mgr.degraded_reason(), (
        "an unsyncable directory left the store undegraded, so its reader keeps accepting "
        "tokens whose consumption may be lost"
    )


def test_tr_u_16n_the_degraded_warnings_do_not_promise_a_recovery_that_cannot_happen(
    tmp_path,
):
    """Both degraded paths must tell the operator the truth: repair, then RESTART.

    Nothing in this process can clear ``_persist_failure``: every writer that does sits
    behind ``validate_refresh_token``, which returns early on ``degraded_reason()``, and the
    one ungated writer leaves early without a tailnet peer claim. A message that says the
    store recovers "until a later write lands" therefore sends the operator away to wait for
    an event that never arrives. This is the same defect an earlier round fixed in the 503
    and in one of these two warnings; the pin covers both so a third site cannot drift.
    """
    import ast
    import inspect
    import textwrap

    from kiro_crew.dashboard import refresh_tokens as rt

    # Read the message CONSTANTS, not the source text. Adjacent string literals are folded
    # by the parser, so a message split across two source lines still arrives here whole --
    # which a substring search over the source misses, and did.
    tree = ast.parse(textwrap.dedent(inspect.getsource(rt.RefreshStateManager._persist)))
    messages = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]
    blob = "\n".join(messages)

    assert "until a later write lands" not in blob, (
        "a degraded-store warning still promises that a later write clears the mark; no "
        "in-process writer can land one, so the operator is told to wait forever. "
        f"messages={[m for m in messages if 'later write' in m]}"
    )
    # The positive requirement, so this pin cannot pass by the sentence merely being deleted.
    assert blob.count("restart the gateway") >= 3, (
        "each degraded path must name the restart that actually clears the mark; found "
        f"{blob.count('restart the gateway')} of the 3 expected (staging unusable, "
        "unsyncable directory, ordinary write fault)"
    )


# -- A non-ASCII signature is a wrong signature, never a crash ----------------
#
# The refresh cookie is request-controlled, and hmac.compare_digest raises
# TypeError on a str holding a non-ASCII character. "\udcff" is what a raw
# non-UTF-8 header byte decodes to; "\ud800" is any lone surrogate.


@pytest.mark.parametrize("bad", ["é", "\udcff", "\ud800"])
def test_non_ascii_signature_is_a_bad_signature_not_a_crash(bad: str) -> None:
    token, _chain, _jti, _exp = generate_refresh_token("alice", family="fam")
    payload = token.split(".", 1)[0]
    valid, _user, reason, _c, _j, _e = validate_refresh_token(f"{payload}.{bad}")
    assert (valid, reason) == (False, "bad signature")
