"""Dev Fleet's removal leases: the gateway's registry, and the backend's holder of them.

A worktree removal in the sandboxed backend holds a removal lease in the gateway, taken
through core's lease route with the app's token, across its protection re-check and
``git worktree remove``; a cutover refuses ``busy`` while one lives. The registry is
core's (``gateway_cutover``), the one that route holds. These tests pin the properties
the app's removals rely on: a lease is a capability, it renews and lapses behind a grace
barrier, its table is capped, the backend's client marks a lost lease, and the pre-spawn
gate refuses a removal's command once its lease is gone. Split from
``test_dev_fleet_gateway_routes.py``, which pins the routes themselves.
"""

from __future__ import annotations

import asyncio
import sys
import time

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.apps.builtins.dev_fleet import live, pointer_broker
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until, await_until


async def _client(app) -> TestClient:
    client = TestClient(TestServer(app))
    await client.start_server()
    return client


@pytest.fixture
def clean_leases(monkeypatch):
    """The gateway's lease registry, core's (the conftest empties its tables), with no
    loss event left in this process's holder state and no cutover committed."""
    from kiro_crew.gateway_cutover import cutover
    from kiro_crew.gateway_cutover import leases as gateway_leases

    live._LEASE_LOSS_EVENTS.clear()
    monkeypatch.setattr(cutover, "_MAKE_LIVE_COMMITTED", False)
    yield gateway_leases
    live._LEASE_LOSS_EVENTS.clear()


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
            time.monotonic() - live._REMOVAL_LEASE_GRACE_SECS - 1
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

    def test_grace_covers_the_git_mutation_timeout(self) -> None:
        """The barrier shields a mutation only while the mutation cannot outlive it:
        pinned against the REAL `git worktree remove` timeout, so a future bump there
        cannot silently reopen the overlap window."""
        from kiro_crew.apps.builtins.dev_fleet import worktree_ops

        assert (
            live._REMOVAL_LEASE_GRACE_SECS
            >= worktree_ops._GIT_WORKTREE_REMOVE_TIMEOUT_SECS + live._REMOVAL_LEASE_RENEW_SECS
        )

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
        clock.advance(live._REMOVAL_LEASE_TTL_SECS + live._REMOVAL_LEASE_GRACE_SECS + 1)
        assert self._acquire("/wt/late") is not None

    def test_the_cap_exceeds_the_parallel_prune_width(self, clean_leases) -> None:
        from kiro_crew.apps.builtins.dev_fleet import worktree_ops

        assert clean_leases._REMOVAL_LEASE_MAX_OUTSTANDING >= 4 * worktree_ops._PRUNE_CONCURRENCY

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

    @pytest.mark.asyncio
    async def test_a_process_with_no_lease_client_is_refused_a_removal_lease(
        self, clean_leases, monkeypatch
    ) -> None:
        """The gateway runs no removal, so with no lease client there is nothing to
        lease from: the removal is refused as unavailable, and no lease is minted."""
        monkeypatch.setattr(live, "_REMOVAL_LEASE_CLIENT", None)
        async with live.removal_lease("/wt/a") as outcome:
            assert outcome.granted is False and outcome.refusal == "unavailable"
            assert not outcome
            assert not clean_leases.removal_in_progress()
            assert "/wt/a" not in live._LEASE_LOSS_EVENTS
        assert not clean_leases._REMOVAL_LEASES


class TestRemovalLeasesFromTheBackend:
    """The heartbeat is driven by a real 20 ms interval, so these tests wait for the
    renewals or the loss they assert on, never for a fixed span of wall clock: a loaded
    runner (or Windows' coarse timer) fits fewer ticks into any span."""

    @staticmethod
    def _install(acquire, renew, release):
        live.install_removal_lease_client((acquire, renew, release))

    @pytest.mark.asyncio
    async def test_lease_goes_through_the_installed_client(self, clean_leases) -> None:
        calls: list[tuple[str, str]] = []

        async def acquire(path: str) -> str | None:
            calls.append(("acquire", path))
            return "cap-1"

        async def renew(token: str) -> bool:
            calls.append(("renew", token))
            return True

        async def release(token: str) -> None:
            calls.append(("release", token))

        self._install(acquire, renew, release)
        try:
            async with live.removal_lease("/wt/a") as granted:
                assert granted.granted is True and granted.refusal is None
                assert not clean_leases._REMOVAL_LEASES, "the backend must not touch gateway state"
        finally:
            live.install_removal_lease_client(None)
        assert calls == [("acquire", "/wt/a"), ("release", "cap-1")]

    @pytest.mark.asyncio
    async def test_the_heartbeat_renews_with_the_capability(
        self, clean_leases, monkeypatch
    ) -> None:
        monkeypatch.setattr(live, "_REMOVAL_LEASE_RENEW_SECS", 0.02)
        renewals: list[str] = []
        third_renewal = asyncio.Event()

        async def acquire(path: str) -> str | None:
            return "cap-hb"

        async def renew(token: str) -> bool:
            renewals.append(token)
            if len(renewals) >= 3:
                third_renewal.set()
            return True

        async def release(token: str) -> None:
            pass

        self._install(acquire, renew, release)
        try:
            async with live.removal_lease("/wt/a") as granted:
                assert granted
                await await_until(third_renewal, what="the third lease renewal")
                assert live.removal_lease_lost("/wt/a") is False
        finally:
            live.install_removal_lease_client(None)
        assert len(renewals) >= 3 and set(renewals) == {"cap-hb"}

    @pytest.mark.asyncio
    async def test_a_refused_renewal_marks_the_lease_lost(self, clean_leases, monkeypatch) -> None:
        """The removal checks this at its mutation boundary and refuses to start."""
        monkeypatch.setattr(live, "_REMOVAL_LEASE_RENEW_SECS", 0.02)

        async def acquire(path: str) -> str | None:
            return "cap-lost"

        async def renew(token: str) -> bool:
            return False

        async def release(token: str) -> None:
            pass

        def lease_lost() -> bool:
            return live.removal_lease_lost("/wt/a")

        self._install(acquire, renew, release)
        try:
            async with live.removal_lease("/wt/a") as granted:
                assert granted
                await async_wait_until(lease_lost)
        finally:
            live.install_removal_lease_client(None)

    @pytest.mark.asyncio
    async def test_a_transient_renewal_outage_is_not_a_loss(
        self, clean_leases, monkeypatch
    ) -> None:
        monkeypatch.setattr(live, "_REMOVAL_LEASE_RENEW_SECS", 0.02)
        failures: list[str] = []

        async def acquire(path: str) -> str | None:
            return "cap-flaky"

        async def renew(token: str) -> bool:
            failures.append(token)
            raise live.PointerUnavailable("blip")

        def third_failure_or_loss() -> bool:
            # Stop at whichever comes first: a regression that loses the lease on the
            # first failure then fails fast at the assertion below, not at the bound.
            return len(failures) >= 3 or live.removal_lease_lost("/wt/a")

        async def release(token: str) -> None:
            pass

        self._install(acquire, renew, release)
        try:
            async with live.removal_lease("/wt/a") as granted:
                assert granted
                await async_wait_until(
                    third_failure_or_loss, describe=lambda: f"{len(failures)} failed renewals"
                )
                assert live.removal_lease_lost("/wt/a") is False
        finally:
            live.install_removal_lease_client(None)

    @pytest.mark.asyncio
    async def test_a_refused_lease_is_not_released(self, clean_leases) -> None:
        calls: list[str] = []

        async def acquire(path: str) -> str | None:
            return None

        async def renew(token: str) -> bool:
            return True

        async def release(token: str) -> None:
            calls.append(token)

        self._install(acquire, renew, release)
        try:
            async with live.removal_lease("/wt/a") as granted:
                assert granted.granted is False and granted.refusal == "busy"
        finally:
            live.install_removal_lease_client(None)
        assert calls == []

    @pytest.mark.asyncio
    async def test_a_broker_outage_is_not_granted(self, clean_leases) -> None:
        async def acquire(path: str) -> str | None:
            raise live.PointerUnavailable("down")

        async def renew(token: str) -> bool:
            raise AssertionError("never renewed what was never granted")

        async def release(token: str) -> None:
            raise AssertionError("never released what was never granted")

        self._install(acquire, renew, release)
        try:
            async with live.removal_lease("/wt/a") as granted:
                assert granted.granted is False and granted.refusal == "unavailable"
        finally:
            live.install_removal_lease_client(None)

    @pytest.mark.asyncio
    async def test_unconfigured_lease_client_refuses(self) -> None:
        acquire, renew, release = pointer_broker.unconfigured_lease_client("no port")
        for call in (acquire("/wt/a"), renew("t"), release("t")):
            with pytest.raises(live.PointerUnavailable, match="no port"):
                await call

    @pytest.mark.asyncio
    async def test_broker_client_round_trips_the_lease_routes(self, clean_leases) -> None:
        seen: list[tuple[str, dict]] = []

        async def token(request: web.Request):
            return web.json_response({"token": "t1"})

        async def lease(request: web.Request):
            body = await request.json()
            seen.append((request.method, body))
            if request.method == "POST":
                busy = body["path"] == "/wt/busy"
                return web.json_response(
                    {"ok": True, "granted": not busy, "token": None if busy else "cap-9"}
                )
            if request.method == "PUT":
                return web.json_response({"ok": True, "renewed": body["token"] == "cap-9"})
            return web.json_response({"ok": True})

        app = web.Application()
        app.router.add_post("/api/apps/dev-fleet/token", token)
        for method in ("POST", "PUT", "DELETE"):
            app.router.add_route(method, pointer_broker.LEASE_ROUTE, lease)
        client = await _client(app)
        try:
            broker = pointer_broker.GatewayPointerBroker(
                origin=f"http://127.0.0.1:{client.server.port}", app_secret="s3cret"
            )
            assert await broker.acquire_removal_lease("/wt/a") == "cap-9"
            assert await broker.acquire_removal_lease("/wt/busy") is None
            assert await broker.renew_removal_lease("cap-9") is True
            assert await broker.renew_removal_lease("stale") is False
            await broker.release_removal_lease("cap-9")
            await broker.aclose()
        finally:
            await client.close()
        assert seen == [
            ("POST", {"path": "/wt/a"}),
            ("POST", {"path": "/wt/busy"}),
            ("PUT", {"token": "cap-9"}),
            ("PUT", {"token": "stale"}),
            ("DELETE", {"token": "cap-9"}),
        ]


class TestThePreSpawnGate:
    """The point of no return: ``_run_cmd`` evaluates ``pre_spawn`` AFTER sandbox
    preparation and immediately before the child is spawned, and a refusal never
    spawns (and cleans up the prepared launcher)."""

    @pytest.mark.asyncio
    async def test_run_cmd_refuses_without_spawning_and_unlinks_the_launcher(
        self, monkeypatch, tmp_path
    ) -> None:
        from kiro_crew.apps.builtins.dev_fleet import runtime

        launcher = tmp_path / "launcher.sh"
        launcher.write_text("#!/bin/sh\n", encoding="utf-8")
        order: list[str] = []

        async def _prep(cmd, *, mode, env=None):
            order.append("prepare")
            return (["/bin/true"], {}, str(launcher))

        async def _spawn(*a, **k):
            order.append("spawn")
            raise AssertionError("must not spawn after a refused gate")

        async def _gate() -> str | None:
            order.append("gate")
            return "refusing: the gateway could not confirm that no cutover overlaps this removal"

        monkeypatch.setattr(runtime, "sandboxed_argv_async", _prep)
        monkeypatch.setattr(runtime, "create_subprocess_limited", _spawn)
        monkeypatch.setattr(runtime, "_trusted_bin", lambda name: "/bin/true")
        rc, out, err = await runtime._run_cmd(["true"], pre_spawn=_gate)
        assert (rc, out) == (-1, "")
        assert err.startswith("refusing: the gateway could not confirm")
        assert order == ["prepare", "gate"], "the gate must run after preparation, never before"
        assert not launcher.exists(), "a refused gate must not leak the prepared launcher"

    @pytest.mark.asyncio
    async def test_run_cmd_proceeds_when_the_gate_allows(self, monkeypatch, tmp_path) -> None:
        from kiro_crew.apps.builtins.dev_fleet import runtime

        order: list[str] = []
        # sys.executable exists on every CI platform; /bin/true does not (macOS
        # has /usr/bin/true, Windows has neither).
        argv = [sys.executable, "-c", "pass"]

        async def _prep(cmd, *, mode, env=None):
            order.append("prepare")
            return (list(argv), {}, None)

        async def _gate() -> str | None:
            order.append("gate")
            return None

        monkeypatch.setattr(runtime, "sandboxed_argv_async", _prep)
        monkeypatch.setattr(runtime, "_trusted_bin", lambda name: sys.executable)
        rc, _out, _err = await runtime._run_cmd(list(argv), pre_spawn=_gate)
        assert rc == 0
        assert order == ["prepare", "gate"]

    @pytest.mark.asyncio
    async def test_confirm_is_an_explicit_renewal(self, clean_leases) -> None:
        renewals: list[str] = []

        async def acquire(path: str) -> str | None:
            return "cap-c"

        async def renew(token: str) -> bool:
            renewals.append(token)
            return True

        async def release(token: str) -> None:
            pass

        live.install_removal_lease_client((acquire, renew, release))
        try:
            assert await live.confirm_removal_lease("/wt/a") is False, "no lease held yet"
            async with live.removal_lease("/wt/a"):
                assert await live.confirm_removal_lease("/wt/a") is True
                assert renewals == ["cap-c"]
            assert await live.confirm_removal_lease("/wt/a") is False, "released"
        finally:
            live.install_removal_lease_client(None)

    @pytest.mark.asyncio
    async def test_confirm_fails_closed_on_refusal_or_outage_and_marks_loss(
        self, clean_leases
    ) -> None:
        answers: list = [False]

        async def acquire(path: str) -> str | None:
            return "cap-d"

        async def renew(token: str) -> bool:
            a = answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return a

        async def release(token: str) -> None:
            pass

        live.install_removal_lease_client((acquire, renew, release))
        try:
            async with live.removal_lease("/wt/a"):
                assert await live.confirm_removal_lease("/wt/a") is False
                assert live.removal_lease_lost("/wt/a") is True
            answers[:] = [live.PointerUnavailable("down")]
            async with live.removal_lease("/wt/b"):
                assert await live.confirm_removal_lease("/wt/b") is False
                assert live.removal_lease_lost("/wt/b") is True
        finally:
            live.install_removal_lease_client(None)

    @pytest.mark.asyncio
    async def test_a_full_ttl_of_unreachable_renewals_is_a_loss(
        self, clean_leases, monkeypatch
    ) -> None:
        """An unreachable gateway has let the lease lapse after one TTL; the holder
        must not keep believing in it just because the failures were 'transient'."""
        monkeypatch.setattr(live, "_REMOVAL_LEASE_RENEW_SECS", 0.02)
        monkeypatch.setattr(live, "_REMOVAL_LEASE_TTL_SECS", 0.08)

        renew_times: list[float] = []

        async def acquire(path: str) -> str | None:
            return "cap-e"

        async def renew(token: str) -> bool:
            renew_times.append(time.monotonic())
            raise live.PointerUnavailable("down for good")

        async def release(token: str) -> None:
            pass

        started = time.monotonic()

        def lost_or_well_past_the_ttl() -> bool:
            # A heartbeat that never gives up keeps renewing; two TTLs of failures
            # end the wait so the check below, not the wait, reports it.
            past = bool(renew_times) and renew_times[-1] - started >= 0.16
            return live.removal_lease_lost("/wt/a") or past

        live.install_removal_lease_client((acquire, renew, release))
        try:
            async with live.removal_lease("/wt/a"):
                await async_wait_until(lost_or_well_past_the_ttl)
                assert live.removal_lease_lost("/wt/a") is True
                assert await live.confirm_removal_lease("/wt/a") is False
        finally:
            live.install_removal_lease_client(None)
