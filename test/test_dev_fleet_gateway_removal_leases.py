"""The gateway's removal lease registry (``gateway_cutover.leases``).

A worktree removal in an app's sandboxed backend holds a removal lease in the gateway,
taken through core's lease route with the app's token, across its protection re-check
and ``git worktree remove``; a cutover refuses ``busy`` while one lives. These tests pin
the registry's properties: a lease is a capability, it renews and lapses behind a grace
barrier, its table is capped, and a cutover and a lease exclude each other. The routes
are pinned by ``test_gateway_cutover_routes.py``.
"""

from __future__ import annotations

import time

import pytest

from kiro_crew.testing.clock import ManualClock


@pytest.fixture
def clean_leases(monkeypatch):
    """The gateway's lease registry, core's, with empty tables and no cutover committed."""
    from kiro_crew.gateway_cutover import cutover
    from kiro_crew.gateway_cutover import leases as gateway_leases

    monkeypatch.setattr(gateway_leases, "_REMOVAL_LEASES", {})
    monkeypatch.setattr(gateway_leases, "_POD_STARTS", {})
    monkeypatch.setattr(cutover, "_MAKE_LIVE_COMMITTED", False)
    yield gateway_leases


class TestRemovalLeasesInTheGateway:
    """Gateway-held CAPABILITIES replace a shared lock file: nothing a sandboxed child
    can unlink, recreate, or name by path decides whether a cutover and a removal
    exclude each other. The registry is Kiro Crew's (``gateway_cutover``), the one the
    backend's lease client reaches through the lease route; these tests pin the
    properties the app's removals rely on."""

    @staticmethod
    def _acquire(path: str) -> str | None:
        from kiro_crew.gateway_cutover import cutover

        return cutover.acquire_removal_lease(path)

    def test_a_lease_is_a_token_and_is_released_by_it(self, clean_leases) -> None:
        leases = clean_leases
        token = self._acquire("/wt/a")
        assert isinstance(token, str) and len(token) >= 24
        assert leases.removal_in_progress() is True
        assert leases.removal_in_progress() is True
        leases.release_removal_lease(token)
        assert leases.removal_in_progress() is False
        leases.release_removal_lease(token)  # idempotent

    def test_a_forged_release_is_a_no_op(self, clean_leases) -> None:
        """Knowing the PATH (or holding the shared app credential) is not enough: only
        the capability returned at acquisition releases the lease."""
        leases = clean_leases
        token = self._acquire("/wt/a")
        leases.release_removal_lease("/wt/a")
        leases.release_removal_lease("not-the-token")
        assert leases.removal_in_progress() is True
        leases.release_removal_lease(token)
        assert leases.removal_in_progress() is False

    def test_renewal_extends_and_a_lapsed_lease_refuses_renewal(
        self, clean_leases, monkeypatch
    ) -> None:
        leases = clean_leases
        token = self._acquire("/wt/a")
        assert token is not None
        leases._REMOVAL_LEASES[token].expires_at = time.monotonic() + 0.5
        assert leases.renew_removal_lease(token) is True
        assert leases._REMOVAL_LEASES[token].expires_at > time.monotonic() + 1
        leases._REMOVAL_LEASES[token].expires_at = time.monotonic() - 1  # TTL passed
        assert leases.renew_removal_lease(token) is False, (
            "a holder that fell behind must learn the lease is lost, even while the "
            "grace barrier still blocks cutovers"
        )

    def test_a_lapsed_lease_keeps_blocking_for_the_grace_barrier(
        self, clean_leases, monkeypatch
    ) -> None:
        """A lease that expired WITHOUT release means its holder may be inside the
        uninterruptible git mutation with no way to be told; cutovers and restarts
        stay excluded for the mutation timeout plus margin, then the barrier lifts."""
        leases = clean_leases
        token = self._acquire("/wt/a")
        assert token is not None
        leases._REMOVAL_LEASES[token].expires_at = time.monotonic() - 1
        assert leases.removal_in_progress() is True
        assert leases.removal_in_progress() is True
        leases._REMOVAL_LEASES[token].expires_at = (
            time.monotonic() - leases._REMOVAL_LEASE_GRACE_SECS - 1
        )
        assert leases.removal_in_progress() is False
        assert token not in leases._REMOVAL_LEASES

    def test_release_ends_the_barrier_early(self, clean_leases) -> None:
        leases = clean_leases
        token = self._acquire("/wt/a")
        assert token is not None
        leases._REMOVAL_LEASES[token].expires_at = time.monotonic() - 1
        assert leases.removal_in_progress()
        leases.release_removal_lease(token)
        assert not leases.removal_in_progress()

    @pytest.mark.asyncio
    async def test_no_lease_while_a_cutover_holds_the_lock(self, clean_leases) -> None:
        from kiro_crew.gateway_cutover import cutover

        async with cutover._MAKE_LIVE_LOCK:
            assert self._acquire("/wt/a") is None
        assert self._acquire("/wt/a") is not None

    def test_outstanding_leases_are_capped_and_the_cap_is_a_refusal(
        self, clean_leases, monkeypatch
    ) -> None:
        """The app token that leases is readable by every build child in the backend's
        namespace, so a child looping on acquire must not grow the gateway's lease table
        without bound (each entry outlives its TTL by the grace barrier). At the cap the
        acquisition is refused (the ordinary ``busy`` answer) and recovers once a lease
        is released or its barrier passes."""
        leases = clean_leases
        clock = ManualClock()
        clock.install(monkeypatch, leases)
        cap = leases._REMOVAL_LEASE_MAX_OUTSTANDING
        tokens = [self._acquire(f"/wt/{i}") for i in range(cap)]
        assert all(tokens)
        assert self._acquire("/wt/overflow") is None
        assert len(leases._REMOVAL_LEASES) == cap, "the refusal must not mint a token"
        leases.release_removal_lease(tokens[0])
        assert self._acquire("/wt/again") is not None
        assert self._acquire("/wt/overflow") is None
        # Expiry past the grace barrier frees the slots too.
        clock.advance(leases._REMOVAL_LEASE_TTL_SECS + leases._REMOVAL_LEASE_GRACE_SECS + 1)
        assert self._acquire("/wt/late") is not None

    def test_no_lease_once_a_cutover_has_committed(self, clean_leases, monkeypatch) -> None:
        from kiro_crew.gateway_cutover import cutover

        monkeypatch.setattr(cutover, "_MAKE_LIVE_COMMITTED", True)
        assert self._acquire("/wt/a") is None

    @pytest.mark.asyncio
    async def test_make_live_refuses_busy_while_a_removal_is_leased(
        self, clean_leases, monkeypatch
    ) -> None:
        from kiro_crew.gateway_cutover import cutover

        async def _inner(*a, **k):
            raise AssertionError("must not run while a removal is leased")

        monkeypatch.setattr(cutover, "_make_live_inner", _inner)
        assert self._acquire("/wt/victim") is not None
        result = await cutover.make_live("/wt/other")
        assert result["ok"] is False and result["code"] == "busy"

    @pytest.mark.asyncio
    async def test_dry_run_ignores_leases(self, clean_leases, monkeypatch) -> None:
        from kiro_crew.gateway_cutover import cutover

        async def _inner(path, dry_run=False, expected_staged=None, *, undo=False):
            return {"ok": True, "dry_run": dry_run}

        monkeypatch.setattr(cutover, "_make_live_inner", _inner)
        assert self._acquire("/wt/victim") is not None
        assert await cutover.make_live("/wt/other", dry_run=True) == {"ok": True, "dry_run": True}
