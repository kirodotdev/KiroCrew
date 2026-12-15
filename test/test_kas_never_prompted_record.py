"""A KAS session that never ran a turn has its engine record deleted when it ends.

The session map names a session from its start, so the teardown also marks the id
unlanded (durably, before any delete), and the next start is a fresh one instead of
a ``session/load`` that would make KAS recreate the record. The record goes only when
the handle never sent a prompt or a KAS command and was not loaded with turns, and
only after a confirmed shutdown, with the flag read again after the kill.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_update_provider import _UNALLOCATABLE_PID

from kiro_crew import kas_record_retirement, released_sessions
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.testing.wait import default_timeout, finished

SID = "sess_5d0c1e2f-3a4b-4c5d-8e6f-7a8b9c0d1e2f"
KEY = "dashboard:chat-1-100"


def _entries() -> dict[str, dict]:
    directory = released_sessions.released_sessions_dir()
    if not directory.exists():
        return {}
    return {p.stem: json.loads(p.read_text()) for p in sorted(directory.glob("*.json"))}


def _provider(
    *, holds: bool = False, kas: bool = True, owns: bool = True, confirmed: bool = True
) -> SimpleNamespace:
    handle = SimpleNamespace(session_id=SID, holds_engine_state=holds)
    provider = SimpleNamespace(
        is_kas_backend=kas,
        _client=SimpleNamespace(_owns_runtime=owns, _handle=handle),
        _kas_shutdown_unconfirmed=False,
    )

    async def shutdown() -> None:
        provider._kas_shutdown_unconfirmed = not confirmed

    provider.shutdown = shutdown
    return provider


def _session_map(calls: list[str]) -> MagicMock:
    smap = MagicMock()
    smap.mark_sid_unlanded = MagicMock(side_effect=lambda *_a: calls.append("mark"))
    smap.aflush = AsyncMock(side_effect=lambda: calls.append("flush"))
    return smap


class TestWhichSessionsCount:
    def test_a_kas_session_that_never_ran_is_named(self):
        assert kas_record_retirement.never_prompted_session(_provider()) == SID

    @pytest.mark.parametrize(
        "provider",
        [
            _provider(holds=True),
            _provider(kas=False),
            _provider(owns=False),
        ],
        ids=["held state", "another backend", "shared runtime"],
    )
    def test_anything_else_is_not(self, provider):
        assert kas_record_retirement.never_prompted_session(provider) == ""

    def test_a_handle_without_the_flag_counts_as_holding_state(self):
        provider = _provider()
        del provider._client._handle.holds_engine_state

        assert kas_record_retirement.never_prompted_session(provider) == ""


class TestTheTeardown:
    @pytest.mark.asyncio
    async def test_a_never_run_session_is_marked_flushed_then_deleted(self):
        calls: list[str] = []
        provider = _provider()
        original = provider.shutdown

        async def shutdown() -> None:
            calls.append("shutdown")
            await original()

        provider.shutdown = shutdown

        await kas_record_retirement.shutdown_retiring_unused(_session_map(calls), KEY, provider)

        assert calls == ["mark", "flush", "shutdown"]
        assert set(_entries()) == {SID}

    @pytest.mark.asyncio
    async def test_a_session_that_ran_keeps_its_record_and_map_entry(self):
        calls: list[str] = []

        await kas_record_retirement.shutdown_retiring_unused(
            _session_map(calls), KEY, _provider(holds=True)
        )

        assert calls == []
        assert _entries() == {}

    @pytest.mark.asyncio
    async def test_an_unconfirmed_shutdown_keeps_the_record(self):
        await kas_record_retirement.shutdown_retiring_unused(
            _session_map([]), KEY, _provider(confirmed=False)
        )

        assert _entries() == {}

    @pytest.mark.asyncio
    async def test_a_turn_that_writes_its_prompt_during_the_teardown_keeps_it(self):
        """Forced order: the flag is read False, then a prompt goes out before the kill ends."""
        provider = _provider()
        original = provider.shutdown

        async def shutdown_while_a_prompt_goes_out() -> None:
            provider._client._handle.holds_engine_state = True
            await original()

        provider.shutdown = shutdown_while_a_prompt_goes_out

        await kas_record_retirement.shutdown_retiring_unused(_session_map([]), KEY, provider)

        assert _entries() == {}

    @pytest.mark.asyncio
    async def test_a_marker_that_cannot_be_written_keeps_the_record(self):
        smap = MagicMock()
        smap.mark_sid_unlanded = MagicMock(side_effect=OSError("map unwritable"))
        smap.aflush = AsyncMock()

        await kas_record_retirement.shutdown_retiring_unused(smap, KEY, _provider())

        assert _entries() == {}

    def test_a_handle_that_moved_to_another_session_keeps_it(self):
        provider = _provider()
        provider._client._handle.session_id = "sess_other"

        assert not kas_record_retirement.retire_never_prompted(provider, SID)
        assert _entries() == {}


def _real_handle() -> tuple[AcpSessionHandle, AcpRuntime]:
    rt = AcpRuntime(work_dir="/tmp", acp_backend="kas")
    proc = MagicMock()
    proc.stdout = asyncio.StreamReader()
    proc.stdin = MagicMock()
    proc.stdin.write = MagicMock()
    proc.stdin.drain = AsyncMock()
    proc.returncode = None
    proc.pid = _UNALLOCATABLE_PID
    rt._process = proc
    rt._pid = _UNALLOCATABLE_PID
    rt._initialized = True
    queue: asyncio.Queue = asyncio.Queue()
    rt._session_queues["sA"] = queue
    return AcpSessionHandle("sA", queue, rt), rt


async def _start_and_abandon(handle: AcpSessionHandle) -> None:
    gen = handle.prompt("hi", timeout=default_timeout())
    with contextlib.suppress(StopAsyncIteration, asyncio.TimeoutError, Exception):
        await finished(gen.__anext__(), "the turn's first event")
    await gen.aclose()


class TestTheHandleFlag:
    def test_a_new_handle_holds_nothing(self):
        handle, _rt = _real_handle()

        assert handle.holds_engine_state is False

    @pytest.mark.asyncio
    async def test_a_prompt_whose_write_fails_still_counts(self):
        """The write can reach the engine before it raises, so the flag is set first."""
        handle, rt = _real_handle()
        rt.send_request = AsyncMock(side_effect=BrokenPipeError("gone"))  # type: ignore[method-assign]

        await _start_and_abandon(handle)

        rt.send_request.assert_awaited_once()
        assert handle.prompts_written == 0
        assert handle.holds_engine_state is True

    @pytest.mark.asyncio
    async def test_a_kas_command_counts_even_when_it_fails(self, monkeypatch):
        from kiro_crew.acp import session_handle_kas

        handle, rt = _real_handle()
        method = next(iter(session_handle_kas._KAS_COMMAND_METHODS.items()))
        rt._agent_capabilities = {"_meta": {"kiro": {"extensionMethods": [method[1]]}}}
        handle._send_awaited = AsyncMock(side_effect=BrokenPipeError("gone"))  # type: ignore[method-assign]

        with contextlib.suppress(BrokenPipeError):
            await handle.kas_command_call(method[0], {})

        assert handle.holds_engine_state is True


class TestEveryTeardownVerbTakesThePath:
    """The session manager's verbs and its close end every provider through the helper."""

    async def _manager_with(self, key: str):
        from session_pool_helpers import _make_manager

        mgr, _factory = _make_manager(pool_size=0)
        provider, _new, _resumed = await mgr.get_or_create(key)
        return mgr, provider

    @pytest.mark.asyncio
    @pytest.mark.parametrize("verb", ["destroy", "remove", "reset"])
    async def test_a_verb_shuts_down_through_the_helper(self, monkeypatch, tmp_path, verb):
        from kiro_crew.session_lifecycle_parts import teardown

        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
        mgr, provider = await self._manager_with(KEY)
        seen: list[tuple] = []

        async def spy(session_map, key, prov):
            seen.append((session_map, key, prov))
            await prov.shutdown()

        monkeypatch.setattr(teardown, "shutdown_retiring_unused", spy)

        await getattr(mgr, verb)(KEY)

        assert [(k, p) for _m, k, p in seen] == [(KEY, provider)]
        assert seen[0][0] is mgr._session_map

    @pytest.mark.asyncio
    @pytest.mark.parametrize("holds", [False, True], ids=["never ran", "ran a turn"])
    async def test_the_account_change_sweep_deletes_only_a_never_run_record(
        self, monkeypatch, tmp_path, holds
    ):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
        monkeypatch.setattr("kiro_crew.session._provider_uses_kiro_identity_store", lambda _p: True)
        mgr, provider = await self._manager_with(KEY)
        mgr.release(KEY)
        provider.is_kas_backend = True
        provider._client = SimpleNamespace(
            _owns_runtime=True, _handle=SimpleNamespace(session_id=SID, holds_engine_state=holds)
        )
        provider._kas_shutdown_unconfirmed = False

        retired, _complete = await mgr.retire_kiro_identity_sessions()

        assert retired == [KEY]
        assert set(_entries()) == (set() if holds else {SID})

    @pytest.mark.asyncio
    @pytest.mark.parametrize("holds", [False, True], ids=["never ran", "ran a turn"])
    async def test_a_flagged_session_is_evicted_deleting_only_a_never_run_record(
        self, monkeypatch, tmp_path, holds
    ):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
        mgr, provider = await self._manager_with(KEY)
        mgr.release(KEY)
        provider.is_kas_backend = True
        provider._client = SimpleNamespace(
            _owns_runtime=True, _handle=SimpleNamespace(session_id=SID, holds_engine_state=holds)
        )
        provider._kas_shutdown_unconfirmed = False
        # What ``flag_identity_stamp_mismatches`` leaves: the flag set, the session id dropped.
        mgr._sessions[KEY].retire_on_identity_change = True
        mgr._session_map.clear_sid(KEY)

        _provider, is_new, _resumed = await mgr.get_or_create(KEY)

        assert is_new
        assert set(_entries()) == (set() if holds else {SID})

    @pytest.mark.asyncio
    @pytest.mark.parametrize("cause", ["dead", "tightened"])
    async def test_an_eviction_that_is_not_a_flag_ends_with_a_plain_shutdown(
        self, monkeypatch, tmp_path, cause
    ):
        """The session id of these causes is kept, so a successor could load the record."""
        from kiro_crew.session_allocation_parts import eviction

        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
        mgr, provider = await self._manager_with(KEY)
        mgr.release(KEY)
        provider.is_kas_backend = True
        provider._client = SimpleNamespace(
            _owns_runtime=True, _handle=SimpleNamespace(session_id=SID, holds_engine_state=False)
        )
        provider._kas_shutdown_unconfirmed = False
        if cause == "tightened":
            monkeypatch.setattr(eviction, "sandbox_tier_tightened", lambda _mode, _cfg: True)
        else:
            provider.is_process_alive.return_value = False

        await mgr._evict_stale_session(KEY, mgr._sessions[KEY])

        provider.shutdown.assert_awaited_once()
        assert _entries() == {}

    @pytest.mark.asyncio
    async def test_close_all_marks_before_the_flush_and_retires_after_the_shutdown(
        self, monkeypatch, tmp_path
    ):
        from kiro_crew.session_lifecycle_parts import fleet

        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
        mgr, provider = await self._manager_with(KEY)
        order: list[str] = []
        provider.client._session_id = SID
        monkeypatch.setattr(fleet, "never_prompted_session", lambda prov: SID)
        # The write-back loop handles ACP providers; the stand-in is read as one.
        from kiro_crew import session as session_mod

        monkeypatch.setattr(session_mod, "_load_acp_provider_type", lambda: type(provider))
        monkeypatch.setattr(
            mgr._session_map, "mark_sid_unlanded", lambda key, sid: order.append(f"mark {key}")
        )
        real_aclose = mgr._session_map.aclose

        async def aclose():
            order.append("flush")
            await real_aclose()

        monkeypatch.setattr(mgr._session_map, "aclose", aclose)
        provider.shutdown = AsyncMock(side_effect=lambda: order.append("shutdown"))
        monkeypatch.setattr(
            fleet, "retire_never_prompted", lambda prov, sid: order.append(f"retire {sid}")
        )

        await mgr.close_all()

        assert order == [f"mark {KEY}", "flush", "shutdown", f"retire {SID}"]


class TestTheWarmPool:
    """A pooled process discarded unclaimed (its TTL ran out) never ran a turn."""

    def _pooled(self, sid: str) -> MagicMock:
        provider = MagicMock()
        provider.is_kas_backend = True
        provider._client = SimpleNamespace(
            _owns_runtime=True,
            _pid=None,
            _handle=SimpleNamespace(session_id=sid, holds_engine_state=False),
        )
        provider.client = provider._client
        provider._kas_shutdown_unconfirmed = False
        provider.shutdown = AsyncMock()
        provider.is_process_alive = MagicMock(return_value=False)
        return provider

    @pytest.mark.asyncio
    async def test_a_pool_of_two_past_its_ttl_leaves_no_record(self, monkeypatch, tmp_path):
        from session_pool_helpers import _make_manager

        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
        mgr, _factory = _make_manager(pool_size=2)
        mgr._schedule_replenish = MagicMock()
        sids = [f"sess_pool{i}-0000-4000-8000-000000000000" for i in range(2)]
        expired = asyncio.get_running_loop().time() - 3600
        for sid in sids:
            mgr._warm_pool.put_nowait((self._pooled(sid), expired))

        await mgr._sweep_warm_pool_once()

        assert set(_entries()) == set(sids)

    @pytest.mark.asyncio
    async def test_a_pooled_process_whose_shutdown_fails_keeps_its_record(
        self, monkeypatch, tmp_path
    ):
        from session_pool_helpers import _make_manager

        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
        mgr, _factory = _make_manager(pool_size=1)
        mgr._schedule_replenish = MagicMock()
        provider = self._pooled(SID)
        provider.shutdown = AsyncMock(side_effect=RuntimeError("kill failed"))
        mgr._dispatch_hard_kill = MagicMock()
        mgr._warm_pool.put_nowait((provider, asyncio.get_running_loop().time() - 3600))

        await mgr._sweep_warm_pool_once()

        assert _entries() == {}

    @pytest.mark.asyncio
    async def test_close_all_deletes_an_unclaimed_pooled_processs_record(
        self, monkeypatch, tmp_path
    ):
        from session_pool_helpers import _make_manager

        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
        mgr, _factory = _make_manager(pool_size=1)
        mgr._warm_pool.put_nowait((self._pooled(SID), asyncio.get_running_loop().time()))

        await mgr.close_all()

        assert set(_entries()) == {SID}
