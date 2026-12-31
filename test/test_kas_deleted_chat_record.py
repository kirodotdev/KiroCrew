"""Deleting a KAS chat deletes that chat's own engine record, and nothing else.

``session_map.json`` is writable by a sandboxed agent, so it only supplies candidates.
An id is deleted only when the chat's own crew-log opening (a gateway-only leaf) names
one of the chat's keys and records ``minted``, the id the engine gave the chat's own
``session/new``; when no key outside the chat maps it; once every own key still mapping
it is durably marked not to resume it; and when nothing live serves it. A kept id
leaves the map as it found it.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from crew_log_drain import assert_drained, settle
from session_pool_helpers import _make_manager
from test_kas_mcp_live_reinject import _handle as _ns_handle
from test_kas_mcp_live_reinject import _provider as _reinject_provider
from test_kas_mcp_live_reinject import _runtime as _reinject_runtime
from test_update_provider import _UNALLOCATABLE_PID

from kiro_crew import kas_record_retirement, released_sessions
from kiro_crew.acp import runtime as acp_runtime
from kiro_crew.acp import runtime_session_create
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.crew_log import emit
from kiro_crew.crew_log import store as crew_log_store
from kiro_crew.crew_log.schema import KIND_SESSION
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.session_map import UNLANDED_SID_FIELD

CHAT_A = "chat-1-100"
CHAT_B = "chat-2-200"
KEY_A = f"dashboard:{CHAT_A}"
KEY_B = f"dashboard:{CHAT_B}"
HISTORY_A = f"dashboard_{CHAT_A}"
SID_A = "sess_1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
SID_B = "sess_6f5e4d3c-2b1a-4f9e-8d7c-6b5a4f3e2d1c"


@pytest.fixture(autouse=True)
def _home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.setenv(emit.CREW_LOG_ENV, "1")
    emit.reset_caches()
    yield
    settle()


def _entries() -> set[str]:
    directory = released_sessions.released_sessions_dir()
    return {p.stem for p in directory.glob("*.json")} if directory.exists() else set()


def _marked_on_disk(mgr, key: str) -> bool:
    on_disk = json.loads(mgr._session_map._path.read_text())
    return on_disk.get("sessions", on_disk)[key].get(UNLANDED_SID_FIELD) is not None


def _open(sid: str, chat: str, *, minted: bool = True) -> None:
    emit.on_session_opened(
        sid, agent="kirocrew", slot=chat, session_key=f"dashboard:{chat}", minted=minted
    )
    assert_drained()


def _manager():
    mgr, _factory = _make_manager(pool_size=0)
    return mgr


async def _delete(mgr, history_key: str = HISTORY_A, *, served: dict | None = None) -> None:
    proven = await asyncio.to_thread(
        kas_record_retirement.proven_chat_records,
        mgr._session_map,
        history_key,
        tuple(served or ()),
    )
    await kas_record_retirement.retire_deleted_chat(mgr, history_key, proven, served or {})


def _runtime() -> AcpRuntime:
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
    return rt


def _kas(session_provider: AcpSessionProvider) -> AcpProvider:
    provider = AcpProvider(acp_backend="kas")
    provider._client = session_provider
    return provider


def _handle(sid: str, rt: AcpRuntime) -> AcpSessionHandle:
    queue: asyncio.Queue = asyncio.Queue()
    rt._session_queues[sid] = queue
    return AcpSessionHandle(sid, queue, rt)


class TestTheProof:
    @pytest.mark.asyncio
    async def test_a_minted_chat_queues_exactly_its_id_after_its_key_is_marked(self, monkeypatch):
        mgr = _manager()
        mgr._session_map.set(KEY_A, SID_A, provider="kas")
        mgr._session_map.set(KEY_B, SID_B, provider="kas")
        _open(SID_A, CHAT_A)
        _open(SID_B, CHAT_B)
        marked_at_schedule: list[bool] = []
        real = kas_record_retirement._schedule

        def schedule(sid, **kw):
            marked_at_schedule.append(mgr._session_map.sid_unlanded_pending(KEY_A))
            return real(sid, **kw)

        monkeypatch.setattr(kas_record_retirement, "_schedule", schedule)

        await _delete(mgr)

        assert _entries() == {SID_A}
        assert marked_at_schedule == [True]
        on_disk = json.loads(mgr._session_map._path.read_text())
        assert SID_A in json.dumps(on_disk.get("sessions", on_disk)[KEY_A])

    @pytest.mark.asyncio
    async def test_a_forged_map_entry_naming_another_chats_id_queues_nothing(self):
        """An agent rewrote chat A's entry to chat B's id and removed B's entry."""
        mgr = _manager()
        _open(SID_A, CHAT_A)
        _open(SID_B, CHAT_B)
        mgr._session_map.set(KEY_A, SID_B, provider="kas")

        await _delete(mgr)

        assert _entries() == set()

    @pytest.mark.asyncio
    async def test_no_crew_log_keeps_the_record(self):
        mgr = _manager()
        mgr._session_map.set(KEY_A, SID_A, provider="kas")

        await _delete(mgr)

        assert _entries() == set()

    @pytest.mark.asyncio
    async def test_an_opening_without_minted_keeps_the_record(self):
        mgr = _manager()
        mgr._session_map.set(KEY_A, SID_A, provider="kas")
        _open(SID_A, CHAT_A, minted=False)

        await _delete(mgr)

        assert crew_log_store.unit_opened_minted(KIND_SESSION, SID_A) is False
        assert _entries() == set()


class TestNobodyElseNeedsIt:
    @pytest.mark.asyncio
    async def test_an_imported_copy_under_another_key_keeps_it(self):
        mgr = _manager()
        mgr._session_map.set(KEY_A, SID_A, provider="kas")
        mgr._session_map.set("slack:C1:1700000000.000100", SID_A, provider="kas")
        _open(SID_A, CHAT_A)

        await _delete(mgr)

        assert _entries() == set()

    @pytest.mark.asyncio
    async def test_a_live_session_serving_the_id_keeps_it(self, monkeypatch):
        mgr = _manager()
        mgr._session_map.set(KEY_A, SID_A, provider="kas")
        _open(SID_A, CHAT_A)
        monkeypatch.setattr(
            kas_record_retirement, "_live_session_ids", lambda _s: frozenset({SID_A})
        )

        await _delete(mgr)

        assert _entries() == set()
        assert not mgr._session_map.sid_unlanded_pending(KEY_A)

    @pytest.mark.asyncio
    async def test_a_start_in_flight_on_its_key_keeps_it_unmarked(self, monkeypatch):
        mgr = _manager()
        mgr._session_map.set(KEY_A, SID_A, provider="kas")
        _open(SID_A, CHAT_A)
        monkeypatch.setattr(mgr, "restoring_start_in_flight", lambda key: key == KEY_A)

        await _delete(mgr)

        assert _entries() == set()
        assert not mgr._session_map.sid_unlanded_pending(KEY_A)

    @pytest.mark.asyncio
    async def test_a_start_that_begins_during_the_mark_keeps_it_unmarked(self, monkeypatch):
        mgr = _manager()
        mgr._session_map.set(KEY_A, SID_A, provider="kas")
        _open(SID_A, CHAT_A)
        marked_at_check: list[bool] = []

        def in_flight(key):
            marked_at_check.append(mgr._session_map.sid_unlanded_pending(key))
            return len(marked_at_check) > 1

        monkeypatch.setattr(mgr, "restoring_start_in_flight", in_flight)

        await _delete(mgr)

        assert marked_at_check == [False, True]
        assert _entries() == set()
        assert not _marked_on_disk(mgr, KEY_A)

    @pytest.mark.asyncio
    async def test_a_session_that_goes_live_after_the_mark_keeps_it_unmarked(self, monkeypatch):
        mgr = _manager()
        mgr._session_map.set(KEY_A, SID_A, provider="kas")
        _open(SID_A, CHAT_A)
        marked_at_check: list[bool] = []

        def live(_sessions):
            marked_at_check.append(mgr._session_map.sid_unlanded_pending(KEY_A))
            return frozenset({SID_A}) if len(marked_at_check) > 1 else frozenset()

        monkeypatch.setattr(kas_record_retirement, "_live_session_ids", live)

        await _delete(mgr)

        assert marked_at_check == [False, True]
        assert _entries() == set()
        assert not mgr._session_map.sid_unlanded_pending(KEY_A)
        assert not _marked_on_disk(mgr, KEY_A)

    @pytest.mark.asyncio
    async def test_a_delete_that_cannot_be_scheduled_leaves_no_marker(self, monkeypatch):
        mgr = _manager()
        mgr._session_map.set(KEY_A, SID_A, provider="kas")
        _open(SID_A, CHAT_A)
        marked_at_schedule: list[bool] = []

        def schedule(_sid, **_kw):
            marked_at_schedule.append(mgr._session_map.sid_unlanded_pending(KEY_A))
            return False

        monkeypatch.setattr(kas_record_retirement, "_schedule", schedule)

        await _delete(mgr)

        assert marked_at_schedule == [True]
        assert not mgr._session_map.sid_unlanded_pending(KEY_A)
        assert not _marked_on_disk(mgr, KEY_A)

    @pytest.mark.asyncio
    async def test_a_keep_leaves_a_marker_that_was_already_there(self, monkeypatch):
        mgr = _manager()
        mgr._session_map.set(KEY_A, SID_A, provider="kas")
        assert mgr._session_map.mark_sid_unlanded(KEY_A, SID_A)
        _open(SID_A, CHAT_A)
        monkeypatch.setattr(kas_record_retirement, "_schedule", lambda _sid, **_kw: False)

        await _delete(mgr)

        assert mgr._session_map.sid_unlanded_pending(KEY_A)
        assert _marked_on_disk(mgr, KEY_A)

    @pytest.mark.asyncio
    async def test_a_not_resume_mark_that_does_not_land_keeps_it(self, monkeypatch):
        mgr = _manager()
        mgr._session_map.set(KEY_A, SID_A, provider="kas")
        _open(SID_A, CHAT_A)
        monkeypatch.setattr(mgr._session_map, "mark_sid_unlanded", lambda *_a: False)

        await _delete(mgr)

        assert _entries() == set()

    @pytest.mark.asyncio
    async def test_an_unconfirmed_shutdown_keeps_the_live_id(self):
        mgr = _manager()
        mgr._session_map.set(KEY_A, SID_A, provider="kas")
        _open(SID_A, CHAT_A)
        provider = MagicMock(_kas_shutdown_unconfirmed=True)

        await _delete(mgr, served={SID_A: provider})

        assert _entries() == set()
        assert not mgr._session_map.sid_unlanded_pending(KEY_A)

    @pytest.mark.asyncio
    async def test_a_confirmed_shutdown_of_the_live_chat_queues_its_id(self):
        mgr = _manager()
        _open(SID_A, CHAT_A)
        provider = MagicMock(_kas_shutdown_unconfirmed=False)

        await _delete(mgr, served={SID_A: provider})

        assert _entries() == {SID_A}

    @pytest.mark.asyncio
    async def test_an_open_chat_whose_session_had_already_ended_queues_its_id(self):
        """The tab was open, but no session was live: nothing to confirm a shutdown of."""
        mgr = _manager()
        _open(SID_A, CHAT_A)

        await _delete(mgr, served={SID_A: None})

        assert _entries() == {SID_A}


class TestTheMintedFact:
    @pytest.mark.parametrize("owns", [True, False], ids=["owned runtime", "shared runtime"])
    def test_it_is_read_through_the_providers_live_handle(self, owns):
        rt = _runtime()
        handle = _handle(SID_A, rt)
        provider = AcpProvider(acp_backend="kas")
        provider._client = AcpSessionProvider(
            handle, rt, owns_runtime=owns, shared_runtime=not owns
        )
        assert kas_record_retirement.minted_session(provider, SID_A) is False

        handle.minted_session_id = SID_A

        assert kas_record_retirement.minted_session(provider, SID_A) is True
        assert kas_record_retirement.minted_session(provider, SID_B) is False

    @pytest.mark.asyncio
    async def test_the_create_path_records_the_id_the_engine_gave(self, monkeypatch, tmp_path):
        rt = _runtime()
        built: list[AcpSessionHandle] = []

        class Stop(Exception):
            pass

        class Spy(AcpSessionHandle):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                built.append(self)

        def stop(*_args):
            raise Stop

        monkeypatch.setattr(acp_runtime, "AcpSessionHandle", Spy)
        # The first call after the handle's per-session facts are set.
        monkeypatch.setattr(runtime_session_create.kas_registry_loopback, "name_session", stop)
        with pytest.raises(Stop):
            await rt._finish_create_session(
                SID_A,
                {"sessionId": SID_A},
                buffered_init=[],
                agent=None,
                crew_agent=None,
                kas_agents=None,
                mcp_servers=[],
                budget=5.0,
                stub_token="",
                denied_tools=frozenset(),
                mirrored_snapshot=None,
                ref_spec=None,
                active_agent="kirocrew",
                session_work_dir=tmp_path,
                projected_sources={},
                payload_snapshot=None,
            )

        assert [h.minted_session_id for h in built] == [SID_A]

    def test_a_session_load_handle_is_never_minted(self):
        handle = _handle(SID_A, _runtime())

        assert handle.minted_session_id == ""

    @pytest.mark.asyncio
    async def test_an_mcp_reinject_swap_does_not_carry_the_mint(self):
        """The swap copies per-session facts onto the ``session/load`` handle, not this one."""
        runtime = _reinject_runtime()
        runtime.new_handle = runtime.load_session.return_value = _handle(SID_A, _runtime())
        provider = _reinject_provider(
            runtime, _ns_handle(session_id=SID_A, minted_session_id=SID_A)
        )
        provider.mark_mcp_config_changed()

        await provider.apply_pending_mcp_reinjection()

        assert provider._handle is runtime.new_handle
        assert runtime.new_handle.minted_session_id == ""
        assert kas_record_retirement.minted_session(_kas(provider), SID_A) is False


class TestTheOpeningEntry:
    def test_minted_is_written_only_when_passed(self):
        _open(SID_A, CHAT_A)
        _open(SID_B, CHAT_B, minted=False)

        assert crew_log_store.unit_opened_minted(KIND_SESSION, SID_A) is True
        assert crew_log_store.unit_opened_minted(KIND_SESSION, SID_B) is False
        assert crew_log_store.unit_opened_minted(KIND_SESSION, "sess_absent") is None
