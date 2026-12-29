"""Unit coverage for gatewayd's backend acquire and the respawn that rebinds a stub.

Covers ``_acquire_backend`` (rejection, spawn vs reuse, declared env, ``secret://`` and
sandbox-sealed temp dirs) and ``_respawn_backend_for_stub`` (give-up exits, writer
teardown, rebind, hazards, subscription replay, the declaring agent and the tool-set
check). Other daemon helpers are in ``test_mcp_gatewayd_coverage.py``; shared doubles
and the autouse registry reset are in ``mcp_gatewayd_coverage_helpers.py``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from mcp_gatewayd_coverage_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _await_kwargs,
    _clean_gateway_globals,
    _drain_task,
    _fake_backend,
    _FakeWriter,
    _pool_key,
)

from kiro_crew.mcp_caller import CallerContext
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway.backend import Backend, BackendGone
from kiro_crew.mcp_gateway.pool import BackendPool, BackendUnavailable
from kiro_crew.mcp_server_policy import shared_server
from kiro_crew.testing.wait import await_until

pytestmark = pytest.mark.xdist_group("mcp_gateway")


# backend acquire / respawn


class TestAcquireBackend:
    @pytest.mark.asyncio
    async def test_unresolvable_server_is_a_clean_rejection(self):
        pool = BackendPool(max_backends=2)
        with pytest.raises(gw._TargetUnknown) as excinfo:
            await gw._acquire_backend(pool, _pool_key(server="ghost-mcp"), lambda k: None)
        assert "ghost-mcp" in str(excinfo.value)

    @pytest.mark.asyncio
    async def test_spawn_reports_was_spawned_and_starts_the_stdout_pump(self, monkeypatch):
        pool = BackendPool(max_backends=2)
        key = _pool_key(server="spawn-mcp")
        backend = _fake_backend(key)
        monkeypatch.setattr(gw, "spawn_backend", AsyncMock(return_value=backend))
        monkeypatch.setattr(gw, "_declared_env_to_forward", lambda k: {})

        got, was_spawned = await gw._acquire_backend(
            pool, key, lambda k: ("demo-bin", ["--stdio"], {"A": "1"}, "/tmp/cov")
        )

        assert got is backend
        assert was_spawned is True
        assert backend._stdout_task is not None
        await _drain_task(backend._stdout_task)
        await pool.shutdown_all(timeout=0.1)

    @staticmethod
    def _mapped(monkeypatch, key) -> tuple[str, Backend]:
        """One approved mapping for *key*, and a spawn that answers with a backend."""
        variable = "KIROCREW_MCP_TARGET_" + key.server_name.upper().replace("-", "_")
        monkeypatch.setenv(variable, "demo-bin --stdio")
        backend = _fake_backend(key)
        monkeypatch.setattr(gw, "spawn_backend", AsyncMock(return_value=backend))
        monkeypatch.setattr(gw, "_declared_env_to_forward", lambda k: {})
        return variable, backend

    @pytest.mark.asyncio
    async def test_a_mapping_replaced_after_the_check_does_not_rename_the_backend(
        self, monkeypatch
    ):
        """``replace-targets`` lands while the spawn reads its folders: the old command
        starts, so policy judges its callbacks as the old command."""
        pool = BackendPool(max_backends=2)
        key = _pool_key(server="swapped-mcp")
        variable, backend = self._mapped(monkeypatch, key)

        def _folders(*_a: Any) -> tuple[str, ...]:
            monkeypatch.setenv(variable, "replacement-bin")
            return ()

        monkeypatch.setattr(gw._scope_hooks, "launch_folders", _folders)
        await gw._acquire_backend(pool, key, lambda k: ("demo-bin", ["--stdio"], {}, "/tmp/cov"))

        assert backend.governed_as is not None
        judged = backend.governed_as.servers
        assert judged == shared_server("swapped-mcp", "demo-bin", ["--stdio"], {}).servers
        assert judged != shared_server("swapped-mcp", "replacement-bin", [], {}).servers
        await _drain_task(backend._stdout_task)
        await pool.shutdown_all()

    @pytest.mark.asyncio
    async def test_a_mapping_replaced_during_the_check_spawns_nothing(self, monkeypatch):
        """Two mappings can start one prefetched command, so an equal command does not
        say which of them was approved."""
        pool = BackendPool(max_backends=2)
        key = _pool_key(server="swapped-mcp")
        variable, _backend = self._mapped(monkeypatch, key)
        asked: list[Any] = []

        def _resolve(_key: Any) -> tuple[str, list[str], dict[str, str], str]:
            asked.append(_key)
            if len(asked) == 2:
                monkeypatch.setenv(variable, "replacement-bin")
            return "demo-bin", ["--stdio"], {}, "/tmp/cov"

        with pytest.raises(gw._TargetUnknown, match="target approval changed"):
            await gw._acquire_backend(pool, key, _resolve)
        assert len(asked) == 2
        gw.spawn_backend.assert_not_awaited()
        await pool.shutdown_all()

    @pytest.mark.asyncio
    async def test_declared_env_is_merged_over_the_inherited_value(self, monkeypatch):
        pool = BackendPool(max_backends=2)
        key = _pool_key(server="declared-mcp")
        backend = _fake_backend(key)
        spawn = AsyncMock(return_value=backend)
        monkeypatch.setattr(gw, "spawn_backend", spawn)
        monkeypatch.setattr(gw, "_declared_env_to_forward", lambda k: {"A": "declared"})

        await gw._acquire_backend(
            pool, key, lambda k: ("demo-bin", [], {"A": "inherited"}, "/tmp/cov")
        )

        assert _await_kwargs(spawn)["env"]["A"] == "declared"
        await _drain_task(backend._stdout_task)
        await pool.shutdown_all(timeout=0.1)

    @pytest.mark.asyncio
    async def test_secret_temp_skips_raw_precheck_and_reaches_spawn_backend(
        self, monkeypatch, caplog
    ) -> None:
        from kiro_crew import sandbox as sandbox_mod

        pool = BackendPool(max_backends=2)
        key = _pool_key(server="secret-temp-mcp")
        backend = _fake_backend(key)
        captured: dict[str, Any] = {}

        async def _spawn_backend(**kwargs: Any) -> Backend:
            captured.update(kwargs)
            captured["env"] = dict(kwargs["env"])
            return backend

        monkeypatch.setattr(gw, "spawn_backend", AsyncMock(side_effect=_spawn_backend))
        raw_reference = "secret://../../../../run/x\nFORGED"
        monkeypatch.setattr(
            gw,
            "_declared_env_to_forward",
            lambda _key: {"TMPDIR": raw_reference},
        )
        classified: list[str] = []

        def _sealed(path: str) -> str:
            classified.append(path)
            return "sealed"

        monkeypatch.setattr(sandbox_mod, "classify_declared_temp_path", _sealed)

        def _resolve(env: dict[str, str], _config: Path):
            if "TMPDIR" not in env:
                return dict(env), set()
            return {**env, "TMPDIR": "/resolved/secret"}, {"TMPDIR"}

        monkeypatch.setattr(gw, "resolve_secret_uris", _resolve)

        with caplog.at_level(logging.WARNING, logger="kiro_crew.mcp_gateway.gatewayd"):
            await gw._acquire_backend(
                pool,
                key,
                lambda _key: ("demo-bin", [], {}, "/tmp/cov"),
            )

        assert classified == []
        assert raw_reference not in caplog.text
        assert captured["env"]["TMPDIR"] == "/resolved/secret"
        assert captured["declared_temp_keys"] == ("TMPDIR",)
        assert captured["secret_env_keys"] == ("TMPDIR",)
        await _drain_task(backend._stdout_task)
        await pool.shutdown_all(timeout=0.1)

    @pytest.mark.asyncio
    async def test_sealed_declared_temp_is_removed_before_spawn(self, monkeypatch, caplog) -> None:
        from kiro_crew import sandbox as sandbox_mod

        pool = BackendPool(max_backends=2)
        key = _pool_key(server="sealed-temp-mcp")
        backend = _fake_backend(key)
        spawn = AsyncMock(return_value=backend)
        monkeypatch.setattr(gw, "spawn_backend", spawn)
        declared = "/sealed/runtime/tmp\nFORGED"
        monkeypatch.setattr(
            gw,
            "_declared_env_to_forward",
            lambda _key: {"TMPDIR": declared, "A": "declared"},
        )
        loop_thread = threading.get_ident()
        classifier_threads: list[int] = []

        def _sealed(_path: str) -> str:
            classifier_threads.append(threading.get_ident())
            return "sealed"

        monkeypatch.setattr(sandbox_mod, "classify_declared_temp_path", _sealed)

        with caplog.at_level(logging.WARNING, logger="kiro_crew.mcp_gateway.gatewayd"):
            await gw._acquire_backend(
                pool,
                key,
                lambda _key: (
                    "demo-bin",
                    [],
                    {"TMPDIR": "/ambient/tmp", "A": "inherited"},
                    "/tmp/cov",
                ),
            )

        kwargs = _await_kwargs(spawn)
        assert declared not in kwargs["env"].values()
        assert not [key for key in kwargs["env"] if key.upper() in ("TMPDIR", "TMP", "TEMP")]
        assert kwargs["declared_temp_keys"] == ()
        assert classifier_threads and all(thread != loop_thread for thread in classifier_threads)
        warning = next(
            record.getMessage()
            for record in caplog.records
            if "ignoring spec-declared" in record.getMessage()
        )
        assert f"TMPDIR={declared!r}" in warning
        assert "\nFORGED" not in warning
        assert "inside the sandbox-sealed runtime parent" in warning
        await _drain_task(backend._stdout_task)
        await pool.shutdown_all(timeout=0.1)

    @pytest.mark.asyncio
    async def test_pool_reuse_reports_was_spawned_false(self, monkeypatch):
        pool = BackendPool(max_backends=2)
        key = _pool_key(server="reuse-mcp")
        backend = _fake_backend(key)
        monkeypatch.setattr(gw, "spawn_backend", AsyncMock(return_value=backend))
        monkeypatch.setattr(gw, "_declared_env_to_forward", lambda k: {})

        first, spawned_first = await gw._acquire_backend(
            pool, key, lambda k: ("demo-bin", [], {}, "/tmp/cov")
        )
        second, spawned_second = await gw._acquire_backend(
            pool, key, lambda k: ("demo-bin", [], {}, "/tmp/cov")
        )

        assert (spawned_first, spawned_second) == (True, False)
        assert first is second
        await _drain_task(backend._stdout_task)
        await pool.shutdown_all(timeout=0.1)


class TestRespawnBackendForStub:
    @pytest.mark.asyncio
    async def test_no_captured_initialize_gives_up(self):
        pool = BackendPool(max_backends=2)
        old = _fake_backend()
        old.detach_stub = AsyncMock(return_value=0)  # type: ignore[method-assign]

        out = await gw._respawn_backend_for_stub(
            pool,
            _pool_key(),
            lambda k: None,
            "stub-r1",
            cast(Any, _FakeWriter()),
            None,
            old,
            None,
            None,
        )

        assert out is None
        old.detach_stub.assert_awaited_once_with("stub-r1")

    @pytest.mark.asyncio
    async def test_old_writer_task_is_cancelled_and_inbox_flushed(self):
        """Late replies for the stub's OTHER in-flight ids must still reach it,
        or kiro-cli hangs waiting on those ids forever."""
        pool = BackendPool(max_backends=2)
        old = _fake_backend()
        old.detach_stub = AsyncMock(return_value=0)  # type: ignore[method-assign]
        old_inbox: asyncio.Queue[bytes] = asyncio.Queue()
        await old_inbox.put(b'{"id":9,"error":{}}\n')
        writer = _FakeWriter()
        parked = asyncio.Event()
        release = asyncio.Event()

        async def _park_writer() -> None:
            parked.set()
            await release.wait()

        old_task = asyncio.create_task(_park_writer())
        await await_until(parked, what="the parked writer task has started")

        try:
            out = await gw._respawn_backend_for_stub(
                pool,
                _pool_key(),
                lambda k: None,
                "stub-r2",
                cast(Any, writer),
                None,
                old,
                old_inbox,
                cast(Any, old_task),
            )

            assert out is None
            assert old_task.done()
            assert writer.writes == [b'{"id":9,"error":{}}\n']
        finally:
            # The respawn's cancel ends the park. `release` ends it at cleanup too, so the
            # writer task never outlives the test if that cancel stops landing.
            release.set()

    @pytest.mark.asyncio
    async def test_acquire_rejection_gives_up_without_churning_spawns(self, monkeypatch):
        pool = BackendPool(max_backends=2)
        old = _fake_backend()
        old.detach_stub = AsyncMock(return_value=0)  # type: ignore[method-assign]
        monkeypatch.setattr(
            gw, "_acquire_backend", AsyncMock(side_effect=BackendUnavailable("breaker open"))
        )

        out = await gw._respawn_backend_for_stub(
            pool,
            _pool_key(),
            lambda k: None,
            "stub-r3",
            cast(Any, _FakeWriter()),
            {"id": 0, "method": "initialize"},
            old,
            None,
            None,
        )

        assert out is None

    @pytest.mark.asyncio
    async def test_prime_failure_gives_up_and_releases_the_reservation(self, monkeypatch):
        key = _pool_key(server="prime-fail-mcp")
        pool = BackendPool(max_backends=2)
        pool.unreserve = MagicMock()  # type: ignore[method-assign]
        old = _fake_backend()
        old.detach_stub = AsyncMock(return_value=0)  # type: ignore[method-assign]
        fresh = _fake_backend(key, pid=5150)
        fresh.prime_initialize = AsyncMock(  # type: ignore[method-assign]
            side_effect=BackendGone("died during prime")
        )
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(fresh, True)))

        out = await gw._respawn_backend_for_stub(
            pool,
            key,
            lambda k: None,
            "stub-r4",
            cast(Any, _FakeWriter()),
            {"id": 0, "method": "initialize"},
            old,
            None,
            None,
        )

        assert out is None
        pool.unreserve.assert_called_once_with(key)

    @pytest.mark.asyncio
    async def test_successful_respawn_rebinds_the_stub_transparently(self, monkeypatch, caplog):
        key = _pool_key(server="respawn-ok-mcp")
        pool = BackendPool(max_backends=2)
        pool.unreserve = MagicMock()  # type: ignore[method-assign]
        old = _fake_backend()
        old.detach_stub = AsyncMock(return_value=0)  # type: ignore[method-assign]
        fresh = _fake_backend(key, pid=6161)
        fresh.prime_initialize = AsyncMock()  # type: ignore[method-assign]
        new_inbox: asyncio.Queue[bytes] = asyncio.Queue()
        fresh.attach_stub = AsyncMock(return_value=new_inbox)  # type: ignore[method-assign]
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(fresh, True)))

        with caplog.at_level("INFO"):
            out = await gw._respawn_backend_for_stub(
                pool,
                key,
                lambda k: None,
                "stub-r5",
                cast(Any, _FakeWriter()),
                {"id": 0, "method": "initialize"},
                old,
                None,
                None,
            )

        assert out is not None
        got_backend, got_inbox, got_task = out
        assert got_backend is fresh
        assert got_inbox is new_inbox
        pool.unreserve.assert_called_once_with(key)
        # The rebind line names the FRESH backend's generation and attempt.
        [rebound] = [r.getMessage() for r in caplog.records if "rebound to fresh" in r.getMessage()]
        # It also names the dead backend's generation, so a chain joins across the respawn.
        assert rebound.endswith(
            fresh.lifecycle_fields("reconnect_succeeded", "success")
            + f" previous_backend_generation_id={old.backend_generation_id}"
        )
        assert fresh.backend_generation_id != old.backend_generation_id
        await _drain_task(got_task)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("other_hazard", [False, True])
    async def test_roots_observation_respawns_private_only_with_another_hazard(
        self, monkeypatch, tmp_path, other_hazard
    ):
        """Roots alone preserve sharing; an unroutable request still retreats."""
        from kiro_crew.mcp_gateway import hazards

        key = _pool_key(server="respawn-hazard-mcp")
        ledger = hazards.HazardLedger(tmp_path / hazards.HAZARDS_FILENAME)
        identity = hazards.launch_identity(
            key.command_args_hash, key.effective_env_hash, key.binary_version
        )
        ledger.record("respawn-hazard-mcp", hazards.HAZARD_ROOTS_REQUESTED, identity)
        if other_hazard:
            ledger.record("respawn-hazard-mcp", hazards.HAZARD_UNROUTABLE_SERVER_REQUEST, identity)
        monkeypatch.setattr(hazards, "_sink", ledger)

        pool = BackendPool(max_backends=2)
        pool.unreserve = MagicMock()  # type: ignore[method-assign]
        old = _fake_backend()
        old.detach_stub = AsyncMock(return_value=0)  # type: ignore[method-assign]
        assert not old.exclusive_token, "old backend must be POOLED for this case"
        fresh = _fake_backend(key, pid=6262)
        fresh.prime_initialize = AsyncMock()  # type: ignore[method-assign]
        new_inbox: asyncio.Queue[bytes] = asyncio.Queue()
        fresh.attach_stub = AsyncMock(return_value=new_inbox)  # type: ignore[method-assign]
        acquire = AsyncMock(return_value=(fresh, True))
        monkeypatch.setattr(gw, "_acquire_backend", acquire)

        out = await gw._respawn_backend_for_stub(
            pool,
            key,
            lambda k: None,
            "stub-hz1",
            cast(Any, _FakeWriter()),
            {"id": 0, "method": "initialize"},
            old,
            None,
            None,
        )

        assert out is not None
        try:
            assert acquire.await_args.kwargs["exclusive_stub_uuid"] == (
                "stub-hz1" if other_hazard else ""
            )
            if other_hazard:
                pool.unreserve.assert_not_called()
            else:
                pool.unreserve.assert_called_once_with(key)
            assert hazards.HAZARD_ROOTS_REQUESTED in ledger.codes_for(
                "respawn-hazard-mcp", identity
            )
        finally:
            await _drain_task(out[2])

    @pytest.mark.asyncio
    async def test_replay_skipped_when_owner_rekeyed_mid_respawn(self, monkeypatch):
        """A ``claim`` frame can retarget this connection's identity during
        the respawn's acquire/prime awaits. The captured URIs belong to the
        OLD principal — replaying them would resubscribe the old owner's
        resources onto the rekeyed stub, the exact leak
        ``evict_stub_subscriptions`` exists to prevent. The replay gate must
        recheck the live owner and skip when it changed."""
        key = _pool_key(server="respawn-rekey-mcp")
        pool = BackendPool(max_backends=2)
        pool.unreserve = MagicMock()  # type: ignore[method-assign]
        old = _fake_backend()
        old.detach_stub = AsyncMock(return_value=0)  # type: ignore[method-assign]
        old.resource_subscription_uris = MagicMock(  # type: ignore[method-assign]
            return_value=["file:///old-owner.txt"]
        )
        fresh = _fake_backend(key, pid=7171)
        fresh.attach_stub = AsyncMock(return_value=asyncio.Queue())  # type: ignore[method-assign]
        fresh.replay_resource_subscriptions = AsyncMock()  # type: ignore[method-assign]
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(fresh, True)))

        old_caller = CallerContext(session_key="dashboard:old")
        conn = gw._StubConn("stub-r6", [], "pool", old_caller)
        # The claim lands while prime_initialize is awaited: the connection
        # identity names a NEW principal before the replay gate runs.
        fresh.prime_initialize = AsyncMock(  # type: ignore[method-assign]
            side_effect=lambda *_a, **_k: setattr(
                conn, "caller", CallerContext(session_key="dashboard:new")
            )
        )

        out = await gw._respawn_backend_for_stub(
            pool,
            key,
            lambda k: None,
            "stub-r6",
            cast(Any, _FakeWriter()),
            {"id": 0, "method": "initialize"},
            old,
            None,
            None,
            caller=old_caller,
            conn=conn,
        )

        assert out is not None  # the respawn itself still succeeds
        fresh.replay_resource_subscriptions.assert_not_awaited()
        _backend, _inbox, task = out
        await _drain_task(task)

    @pytest.mark.asyncio
    async def test_replay_proceeds_when_owner_unchanged(self, monkeypatch):
        """Control for the rekey gate: an unchanged owner still gets its
        subscriptions replayed onto the fresh backend."""
        key = _pool_key(server="respawn-stable-mcp")
        pool = BackendPool(max_backends=2)
        pool.unreserve = MagicMock()  # type: ignore[method-assign]
        old = _fake_backend()
        old.detach_stub = AsyncMock(return_value=0)  # type: ignore[method-assign]
        old.resource_subscription_uris = MagicMock(  # type: ignore[method-assign]
            return_value=["file:///same-owner.txt"]
        )
        fresh = _fake_backend(key, pid=7272)
        fresh.prime_initialize = AsyncMock()  # type: ignore[method-assign]
        fresh.attach_stub = AsyncMock(return_value=asyncio.Queue())  # type: ignore[method-assign]
        fresh.replay_resource_subscriptions = AsyncMock()  # type: ignore[method-assign]
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(fresh, True)))

        same_caller = CallerContext(session_key="dashboard:same")
        conn = gw._StubConn("stub-r7", [], "pool", same_caller)

        out = await gw._respawn_backend_for_stub(
            pool,
            key,
            lambda k: None,
            "stub-r7",
            cast(Any, _FakeWriter()),
            {"id": 0, "method": "initialize"},
            old,
            None,
            None,
            caller=same_caller,
            conn=conn,
        )

        assert out is not None
        fresh.replay_resource_subscriptions.assert_awaited_once_with(
            "stub-r7", ["file:///same-owner.txt"], caller=same_caller
        )
        _backend, _inbox, task = out
        await _drain_task(task)

    # validating the replacement's tool set

    @staticmethod
    def _surface_pair(*, served, published, stub="stub-r8"):
        """An old backend that already served *served* TO ``stub``, and a fresh
        one that publishes *published* — both as projected tool surfaces."""
        old = _fake_backend()
        old.detach_stub = AsyncMock(return_value=0)  # type: ignore[method-assign]
        if served is not None:
            old._served_tool_surfaces[stub] = served
        fresh = _fake_backend(_pool_key(server="respawn-surface-mcp"), pid=8383)
        fresh.prime_initialize = AsyncMock()  # type: ignore[method-assign]
        fresh.attach_stub = AsyncMock(return_value=asyncio.Queue())  # type: ignore[method-assign]
        fresh.probe_tool_surface = AsyncMock(return_value=published)  # type: ignore[method-assign]
        return old, fresh

    @pytest.mark.asyncio
    async def test_a_replacement_whose_tool_set_moved_is_adopted_and_relisted(self, monkeypatch):
        """A server rebuilt in place with a renamed tool is adopted, and the
        session is told to re-read the tool list, instead of being told to
        reconnect by hand. The stale tool is refused until it re-reads; a tool
        whose schema did not move keeps working on the replacement."""
        key = _pool_key(server="respawn-surface-mcp")
        pool = BackendPool(max_backends=2)
        pool.unreserve = MagicMock()  # type: ignore[method-assign]
        old, fresh = self._surface_pair(
            served={"read_file": '{"type":"object"}', "list_dir": '{"type":"object"}'},
            published={"readFile": '{"type":"object"}', "list_dir": '{"type":"object"}'},
        )
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(fresh, True)))
        audits: list[tuple] = []
        monkeypatch.setattr(gw, "_audit_replacement_validated", lambda *a: audits.append(a))

        out = await gw._respawn_backend_for_stub(
            pool,
            key,
            lambda k: None,
            "stub-r8",
            cast(Any, _FakeWriter()),
            {"id": 0, "method": "initialize"},
            old,
            None,
            None,
            caller=CallerContext(session_key="dashboard:1"),
        )

        assert out is not None
        fresh.attach_stub.assert_awaited_once_with("stub-r8", agent="")
        pool.unreserve.assert_called_once_with(key)
        _backend, inbox, task = out
        # The session is told its tool list changed, so the client re-reads it.
        assert json.loads(inbox.get_nowait()) == {
            "jsonrpc": "2.0",
            "method": "notifications/tools/list_changed",
        }
        await _drain_task(task)
        # A call built against the old schema of a moved tool is refused, naming
        # it and no tool outside the session's grant.
        refusal = fresh.stale_tool_refusal(
            "stub-r8", {"id": 3, "method": "tools/call", "params": {"name": "read_file"}}
        )
        assert "read_file" in refusal and "readFile" not in refusal
        # A tool that did not move is still served.
        assert (
            fresh.stale_tool_refusal(
                "stub-r8", {"id": 4, "method": "tools/call", "params": {"name": "list_dir"}}
            )
            == ""
        )
        assert audits and audits[-1][0] == "dashboard:1"
        assert audits[-1][2] == "allowed"
        assert "gone=read_file" in audits[-1][3]

    @pytest.mark.asyncio
    async def test_an_unchanged_tool_set_is_adopted(self, monkeypatch):
        """Control: the check must not cost the transparent recovery when the
        replacement publishes what the session was already told."""
        key = _pool_key(server="respawn-surface-mcp")
        pool = BackendPool(max_backends=2)
        pool.unreserve = MagicMock()  # type: ignore[method-assign]
        same = {"read_file": '{"type":"object"}'}
        old, fresh = self._surface_pair(served=same, published=dict(same), stub="stub-r9")
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(fresh, True)))

        out = await gw._respawn_backend_for_stub(
            pool,
            key,
            lambda k: None,
            "stub-r9",
            cast(Any, _FakeWriter()),
            {"id": 0, "method": "initialize"},
            old,
            None,
            None,
        )

        assert out is not None
        # ``agent`` carries the dead backend's per-stub label onto the
        # replacement, so a render spooled after the respawn still names its
        # producing agent. Empty here: this double declares none.
        fresh.attach_stub.assert_awaited_once_with("stub-r9", agent="")
        # Nothing changed, so the session is not told to re-read anything.
        assert out[1].empty()
        await _drain_task(out[2])

    @pytest.mark.asyncio
    async def test_an_addition_only_rebuild_tells_the_session_to_relist(self, monkeypatch):
        """A replacement that only ADDS a tool refuses nothing, but the open
        session is still told to re-read the list so it can find the new tool."""
        key = _pool_key(server="respawn-surface-mcp")
        pool = BackendPool(max_backends=2)
        pool.unreserve = MagicMock()  # type: ignore[method-assign]
        same = {"read_file": '{"type":"object"}'}
        old, fresh = self._surface_pair(
            served=same,
            published={**same, "list_dir": '{"type":"object"}'},
            stub="stub-r10",
        )
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(fresh, True)))

        out = await gw._respawn_backend_for_stub(
            pool,
            key,
            lambda k: None,
            "stub-r10",
            cast(Any, _FakeWriter()),
            {"id": 0, "method": "initialize"},
            old,
            None,
            None,
        )

        assert out is not None
        assert json.loads(out[1].get_nowait()) == {
            "jsonrpc": "2.0",
            "method": "notifications/tools/list_changed",
        }
        assert fresh._stale_tools == {}
        await _drain_task(out[2])

    @pytest.mark.asyncio
    async def test_the_respawn_carries_the_agent_read_before_the_detach(self, monkeypatch):
        """The replacement inherits the dead backend's per-stub agent.

        ``detach_stub`` stays real here because it prunes ``_stub_agents``: an agent
        read after it would be ``""``, and the replacement's callbacks would be refused.
        """
        key = _pool_key(server="respawn-surface-mcp")
        pool = BackendPool(max_backends=2)
        pool.unreserve = MagicMock()  # type: ignore[method-assign]
        same = {"read_file": '{"type":"object"}'}
        old, fresh = self._surface_pair(served=same, published=dict(same), stub="stub-r21")
        # Real detach, and a real attach to populate what it prunes.
        del old.detach_stub
        await old.attach_stub("stub-r21", agent="gpu-dev")
        assert old.agent_for_stub("stub-r21") == "gpu-dev", "premise: the agent is recorded"
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(fresh, True)))

        out = await gw._respawn_backend_for_stub(
            pool,
            key,
            lambda k: None,
            "stub-r21",
            cast(Any, _FakeWriter()),
            {"id": 0, "method": "initialize"},
            old,
            None,
            None,
        )

        assert out is not None
        fresh.attach_stub.assert_awaited_once_with("stub-r21", agent="gpu-dev")
        # And the detach really did run, so the pass above is about ordering
        # rather than about a detach that never happened.
        assert old.agent_for_stub("stub-r21") == ""
        await _drain_task(out[2])

    @pytest.mark.asyncio
    async def test_the_respawn_acquire_carries_the_agent_too(self, monkeypatch):
        """The SPAWN needs the agent, not just the attach that follows it.

        A private backend's sidecar is named for its agent and read at spawn
        (``_declared_env_for_private_backend``); without it the replacement gets no
        declared env and dies at prime.
        """
        key = _pool_key(server="respawn-surface-mcp")
        pool = BackendPool(max_backends=2)
        pool.unreserve = MagicMock()  # type: ignore[method-assign]
        same = {"read_file": '{"type":"object"}'}
        old, fresh = self._surface_pair(served=same, published=dict(same), stub="stub-r22")
        del old.detach_stub
        await old.attach_stub("stub-r22", agent="gpu-dev")
        acquire = AsyncMock(return_value=(fresh, True))
        monkeypatch.setattr(gw, "_acquire_backend", acquire)

        out = await gw._respawn_backend_for_stub(
            pool,
            key,
            lambda k: None,
            "stub-r22",
            cast(Any, _FakeWriter()),
            {"id": 0, "method": "initialize"},
            old,
            None,
            None,
        )

        assert out is not None
        assert acquire.await_args is not None
        assert acquire.await_args.kwargs.get("declaring_agent") == "gpu-dev", (
            "the respawn spawned without its declaring agent, so a private "
            "backend's replacement would come up with no declared env"
        )
        await _drain_task(out[2])

    @pytest.mark.asyncio
    async def test_a_replacement_that_cannot_be_asked_is_not_adopted(self, monkeypatch):
        """A probe that establishes nothing is not agreement. The old backend
        answered a listing projectably, so a replacement that will not is the
        change — adopting on an unanswered probe would be the silent path again."""
        pool = BackendPool(max_backends=2)
        pool.unreserve = MagicMock()  # type: ignore[method-assign]
        old, fresh = self._surface_pair(
            served={"read_file": '{"type":"object"}'}, published=None, stub="stub-r10"
        )
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(fresh, True)))

        with pytest.raises(gw._ReplacementRefused):
            await gw._respawn_backend_for_stub(
                pool,
                _pool_key(server="respawn-surface-mcp"),
                lambda k: None,
                "stub-r10",
                cast(Any, _FakeWriter()),
                {"id": 0, "method": "initialize"},
                old,
                None,
                None,
            )

        fresh.attach_stub.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_an_owner_rekeyed_mid_respawn_is_not_adopted(self, monkeypatch):
        """A claim can retarget this connection during the probe. Both sides of
        the comparison belong to the CAPTURED caller, so across a rekey it
        describes a principal that does not own the stub — and re-probing would
        race the same way."""
        pool = BackendPool(max_backends=2)
        pool.unreserve = MagicMock()  # type: ignore[method-assign]
        same = {"read_file": '{"type":"object"}'}
        # The tool set AGREES; only the owner moved.
        old, fresh = self._surface_pair(served=same, published=dict(same), stub="stub-r14")
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(fresh, True)))
        audits: list[tuple] = []
        monkeypatch.setattr(gw, "_audit_replacement_validated", lambda *a: audits.append(a))

        captured = CallerContext(session_key="dashboard:old-owner")
        conn = gw._StubConn(
            "stub-r14", [], "pool", CallerContext(session_key="dashboard:new-owner")
        )

        with pytest.raises(gw._ReplacementRefused):
            await gw._respawn_backend_for_stub(
                pool,
                _pool_key(server="respawn-surface-mcp"),
                lambda k: None,
                "stub-r14",
                cast(Any, _FakeWriter()),
                {"id": 0, "method": "initialize"},
                old,
                None,
                None,
                caller=captured,
                conn=conn,
            )

        fresh.attach_stub.assert_not_awaited()
        assert audits and audits[0][2] == "denied"
        assert "retargeted mid-respawn" in audits[0][3]

    @pytest.mark.asyncio
    async def test_a_rekey_landing_after_validation_still_refuses(self, monkeypatch):
        """attach_stub and the subscription replay both await, so a claim can
        land AFTER the check beside the comparison. The re-check before the
        return is the one that closes that window; the earlier one only saves
        the attach."""
        pool = BackendPool(max_backends=2)
        pool.unreserve = MagicMock()  # type: ignore[method-assign]
        same = {"read_file": '{"type":"object"}'}
        old, fresh = self._surface_pair(served=same, published=dict(same), stub="stub-r18")
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(fresh, True)))

        owner = CallerContext(session_key="dashboard:old-owner")
        conn = gw._StubConn("stub-r18", [], "pool", owner)

        async def _attach_then_rekey(stub_uuid, *, agent=""):
            # The claim lands during the adoption await, past the early check.
            conn.caller = CallerContext(session_key="dashboard:new-owner")
            return asyncio.Queue()

        fresh.attach_stub = AsyncMock(side_effect=_attach_then_rekey)  # type: ignore[method-assign]
        fresh.detach_stub = AsyncMock(return_value=0)  # type: ignore[method-assign]

        with pytest.raises(gw._ReplacementRefused):
            await gw._respawn_backend_for_stub(
                pool,
                _pool_key(server="respawn-surface-mcp"),
                lambda k: None,
                "stub-r18",
                cast(Any, _FakeWriter()),
                {"id": 0, "method": "initialize"},
                old,
                None,
                None,
                caller=owner,
                conn=conn,
            )

        # The stub it had just attached is released, or the refcount holds a stub
        # that is about to be told the adoption failed.
        fresh.attach_stub.assert_awaited_once_with("stub-r18", agent="")
        fresh.detach_stub.assert_awaited_once_with("stub-r18")

    @pytest.mark.asyncio
    async def test_an_unchanged_owner_still_adopts(self, monkeypatch):
        """Control for the rekey gate: the same owner is not a rekey, and a
        connection that cannot answer the question is not one either."""
        pool = BackendPool(max_backends=2)
        pool.unreserve = MagicMock()  # type: ignore[method-assign]
        same = {"read_file": '{"type":"object"}'}
        old, fresh = self._surface_pair(served=same, published=dict(same), stub="stub-r15")
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(fresh, True)))

        owner = CallerContext(session_key="dashboard:same")

        out = await gw._respawn_backend_for_stub(
            pool,
            _pool_key(server="respawn-surface-mcp"),
            lambda k: None,
            "stub-r15",
            cast(Any, _FakeWriter()),
            {"id": 0, "method": "initialize"},
            old,
            None,
            None,
            caller=owner,
            conn=gw._StubConn("stub-r15", [], "pool", owner),
        )

        assert out is not None
        fresh.attach_stub.assert_awaited_once_with("stub-r15", agent="")
        await _drain_task(out[2])

    @pytest.mark.asyncio
    async def test_no_listing_ever_served_skips_the_probe_entirely(self, monkeypatch):
        """With no claim on record there is nothing a replacement can
        contradict, so the recovery this path already performs must not become a
        failure — and the extra round-trip must not be paid either."""
        pool = BackendPool(max_backends=2)
        pool.unreserve = MagicMock()  # type: ignore[method-assign]
        old, fresh = self._surface_pair(served=None, published=None, stub="stub-r11")
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(fresh, True)))

        out = await gw._respawn_backend_for_stub(
            pool,
            _pool_key(server="respawn-surface-mcp"),
            lambda k: None,
            "stub-r11",
            cast(Any, _FakeWriter()),
            {"id": 0, "method": "initialize"},
            old,
            None,
            None,
        )

        assert out is not None
        fresh.probe_tool_surface.assert_not_awaited()
        await _drain_task(out[2])

    @pytest.mark.asyncio
    async def test_an_adopted_replacement_is_audited_too(self, monkeypatch):
        """Both outcomes are access decisions about which process may answer a
        live session. Recording only refusals would leave the swap this guard
        exists to make visible as a rotating log line and nothing more — and it
        must be recorded in the no-anchor case especially, which is exactly where
        nothing checked it."""
        pool = BackendPool(max_backends=2)
        pool.unreserve = MagicMock()  # type: ignore[method-assign]
        audits: list[tuple] = []
        monkeypatch.setattr(gw, "_audit_replacement_validated", lambda *a: audits.append(a))
        same = {"read_file": '{"type":"object"}'}

        for stub, served, expected in (
            ("stub-r16", same, "verified: 1 tool(s) unchanged"),
            ("stub-r17", None, "not verified"),
        ):
            old, fresh = self._surface_pair(
                served=served,
                published=dict(same) if served is not None else None,
                stub=stub,
            )
            monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(fresh, True)))

            out = await gw._respawn_backend_for_stub(
                pool,
                _pool_key(server="respawn-surface-mcp"),
                lambda k: None,
                stub,
                cast(Any, _FakeWriter()),
                {"id": 0, "method": "initialize"},
                old,
                None,
                None,
                caller=CallerContext(session_key=f"dashboard:{stub}"),
            )

            assert out is not None
            await _drain_task(out[2])

        assert [a[2] for a in audits] == ["allowed", "allowed"]
        assert "verified: 1 tool(s) unchanged" in audits[0][3]
        assert "not verified" in audits[1][3]

    @pytest.mark.asyncio
    async def test_the_validated_surface_survives_into_the_next_respawn(self, monkeypatch):
        """The claim follows the SESSION, not the process. Without carrying it
        the replacement starts anchor-less, so a second respawn of the same stub
        adopts blindly while the client's frozen tool set is still its original
        listing — the guard would cover only the first swap in a session's life."""
        pool = BackendPool(max_backends=3)
        pool.unreserve = MagicMock()  # type: ignore[method-assign]
        same = {"read_file": '{"type":"object"}'}
        old, first = self._surface_pair(served=same, published=dict(same), stub="stub-r19")
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(first, True)))

        out = await gw._respawn_backend_for_stub(
            pool,
            _pool_key(server="respawn-surface-mcp"),
            lambda k: None,
            "stub-r19",
            cast(Any, _FakeWriter()),
            {"id": 0, "method": "initialize"},
            old,
            None,
            None,
        )
        assert out is not None
        await _drain_task(out[2])

        # The adopted backend now holds the session's claim...
        assert first.served_tool_surface("stub-r19") == same

        # ...so when IT dies, the second replacement is compared with it too,
        # and a tool it dropped is refused until the session re-reads the list.
        second = _fake_backend(_pool_key(server="respawn-surface-mcp"), pid=9494)
        second.prime_initialize = AsyncMock()  # type: ignore[method-assign]
        second.attach_stub = AsyncMock(return_value=asyncio.Queue())  # type: ignore[method-assign]
        second.probe_tool_surface = AsyncMock(return_value={})  # type: ignore[method-assign]
        first.detach_stub = AsyncMock(return_value=0)  # type: ignore[method-assign]
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(second, True)))

        out = await gw._respawn_backend_for_stub(
            pool,
            _pool_key(server="respawn-surface-mcp"),
            lambda k: None,
            "stub-r19",
            cast(Any, _FakeWriter()),
            {"id": 0, "method": "initialize"},
            first,
            None,
            None,
        )
        assert out is not None
        await _drain_task(out[2])

        # The carried claim is what the second comparison ran against.
        assert "read_file" in second.stale_tool_refusal(
            "stub-r19", {"id": 5, "method": "tools/call", "params": {"name": "read_file"}}
        )

    @pytest.mark.asyncio
    async def test_a_co_pooled_stubs_listing_is_not_this_stubs_anchor(self, monkeypatch):
        """One backend serves several sessions. The comparison must be about the
        session being recovered, not whichever tenant listed most recently — a
        sibling's listing must neither supply nor suppress this stub's anchor."""
        pool = BackendPool(max_backends=2)
        pool.unreserve = MagicMock()  # type: ignore[method-assign]
        # Only the SIBLING was ever served a listing.
        old, fresh = self._surface_pair(
            served={"read_file": '{"type":"object"}'},
            published={"totally": '{"type":"object"}'},
            stub="stub-sibling",
        )
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(fresh, True)))

        out = await gw._respawn_backend_for_stub(
            pool,
            _pool_key(server="respawn-surface-mcp"),
            lambda k: None,
            "stub-r12",
            cast(Any, _FakeWriter()),
            {"id": 0, "method": "initialize"},
            old,
            None,
            None,
        )

        # Adopted: stub-r12 holds no declaration, so the replacement's very
        # different tool set contradicts nothing it was told.
        assert out is not None
        fresh.probe_tool_surface.assert_not_awaited()
        await _drain_task(out[2])

    @pytest.mark.asyncio
    async def test_the_anchor_is_read_before_the_detach_that_prunes_it(self, monkeypatch):
        """Real ``detach_stub`` drops the stub's anchor. Reading it after the
        detach would report "nothing was ever served" for a session that was
        told plenty, and serve a call to a tool the replacement moved."""
        pool = BackendPool(max_backends=2)
        pool.unreserve = MagicMock()  # type: ignore[method-assign]
        old, fresh = self._surface_pair(
            served={"read_file": '{"type":"object"}'},
            published={"readFile": '{"type":"object"}'},
            stub="stub-r13",
        )
        # NOT mocked: the real detach prunes the per-stub anchor.
        del old.detach_stub
        await old.attach_stub("stub-r13")
        monkeypatch.setattr(gw, "_acquire_backend", AsyncMock(return_value=(fresh, True)))

        out = await gw._respawn_backend_for_stub(
            pool,
            _pool_key(server="respawn-surface-mcp"),
            lambda k: None,
            "stub-r13",
            cast(Any, _FakeWriter()),
            {"id": 0, "method": "initialize"},
            old,
            None,
            None,
        )
        assert out is not None
        await _drain_task(out[2])

        assert "read_file" in fresh.stale_tool_refusal(
            "stub-r13", {"id": 6, "method": "tools/call", "params": {"name": "read_file"}}
        )
