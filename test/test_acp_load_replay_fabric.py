"""How much of a stored conversation a Kiro Agent load replays, with the Runtime Fabric on.

Every replayed frame is read and dropped on the event loop, so a load asks the engine for
the last turn alone. Pinned here: both loads of a re-open ask for it, the proof that the
history came back is as strong as with the whole replay, an engine that does not know the
fields still works, and with the fabric off the request and the proof are main's. The
engine's side was measured on the real one: it replays from the start of the last turn,
counts the entries before it (``_meta.replayWindow.remainingOlder``), reports neither for an
emptied history, and answers an error for a missing record when ``requireExisting`` is set.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from acp_runtime_helpers import _fast_no_report_ceiling  # noqa: F401
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _drain, _feed, _make_runtime, _start_reader, _stop_reader

from kiro_crew.acp import runtime as runtime_facade
from kiro_crew.acp.harness import SessionExtras
from kiro_crew.acp.kas_settings_mcp import stamp_settings_mcp
from kiro_crew.acp.runtime_reader_loop import _runtime_rpc_exception
from kiro_crew.acp.session_handle import AcpRuntimeError, AcpSessionHandle
from kiro_crew.acp.session_handle_runtime_contract import AcpResumeNotRestored
from kiro_crew.acp.types import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_KAS,
    METHOD_SESSION_LOAD,
    METHOD_SET_MODE,
)
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.start_priority import StartPriority

_SID = "sess-replay"
_AGENT = "kirocrew"
#: More web servers than the engine connects at once (``acp.start_steps_fabric``).
_MANY = 20


def _servers(count: int) -> dict[str, Any]:
    return {
        f"own-{n}": {"type": "http", "url": f"https://own-{n}.example/mcp"} for n in range(count)
    }


@pytest.fixture(autouse=True)
def _no_pooled_stub_read(_floor_monkeypatch):
    """Skip the pooled-stub hop, which reads the agent's spec from disk."""
    _floor_monkeypatch.setattr(
        runtime_facade,
        "_pooled_session_servers_and_ref_spec",
        lambda *_a, **_k: ([], None, (), ()),
    )


def _turn_frame(sid: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {
            "sessionId": sid,
            "update": {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": "an old answer"},
                "_meta": {"kiro": {"replay": True}},
            },
        },
    }


class _Engine:
    """Answers the runtime's requests as the engine does, its replay on the real pipe.

    *entries* is how many entries the stored conversation has, ``None`` when there is no
    record of it. *shown* is how many frames the last turn replays: a turn whose entries
    show nothing replays none. *knows_fields* is False for an engine that reads neither
    ``replayLimit`` nor ``requireExisting``.
    """

    def __init__(
        self, reader, *, entries: int | None, shown: int = 1, knows_fields: bool = True
    ) -> None:
        self.reader = reader
        self.entries = entries
        self.shown = shown
        self.knows_fields = knows_fields
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.mode = _AGENT
        #: Put in place of the window a load with a limit is answered with.
        self.meta: Any = None

    async def __call__(self, method: str, params: dict[str, Any], timeout=None, **_kw) -> dict:
        self.sent.append((method, params))
        if method == METHOD_SET_MODE:
            self.mode = params["modeId"]
        if method != METHOD_SESSION_LOAD:
            return {}
        kiro = params["_meta"]["kiro"]
        limit = kiro.get("replayLimit") if self.knows_fields else None
        if self.entries is None:
            if self.knows_fields and kiro.get("requireExisting") is True:
                raise _runtime_rpc_exception(
                    {"code": -32000, "message": f"Session '{_SID}' not found"}
                )
            self.entries = 0  # the engine makes a new, empty record under that id
        replayed = self.entries if limit is None else min(self.entries, self.shown)
        for _ in range(replayed):
            _feed(self.reader, _turn_frame(_SID))
        await _drain(self.reader)
        answer: dict[str, Any] = {
            "modes": {
                "currentModeId": self.mode,
                "availableModes": [{"id": entry["id"]} for entry in kiro["customAgents"]],
            },
            "models": [],
        }
        if limit is not None:
            older = self.entries - replayed
            answer["_meta"] = {"replayWindow": {"hasMore": older > 0, "remainingOlder": older}}
        if self.meta is not None:
            answer["_meta"] = self.meta
        return answer

    def loads(self) -> list[dict[str, Any]]:
        return [params for method, params in self.sent if method == METHOD_SESSION_LOAD]


def _kiro(load: dict[str, Any]) -> dict[str, Any]:
    return load["_meta"]["kiro"]


async def _load(
    monkeypatch,
    tmp_path,
    *,
    own: int = 0,
    require_replay: bool = True,
    meta=None,
    session_key: str = "",
    before=None,
    **engine,
):
    """One ``load_session`` with the real reader: (runtime, engine, evict, its outcome).

    *own* makes it a re-open a person waits on whose agent brings that many web servers.
    *before* gets the runtime before it loads.
    """
    rt, reader, _proc = _make_runtime()
    rt._pid = None
    rt._acp_backend = ACP_BACKEND_KAS
    rt._can_load_session = True
    rt._agent_capabilities = {"sessionCapabilities": {"close": {}}}
    wire = _Engine(reader, **engine)
    wire.meta = meta
    evict = AsyncMock()

    async def _agents(agent, **_kw):
        entry = {"id": agent, "prompt": "p", "tools": ["fs_read"]}
        if own:
            entry["mcpServers"] = _servers(own)
        return SessionExtras(custom_agents=stamp_settings_mcp([entry], agent, tmp_path))

    monkeypatch.setattr(rt, "_send_and_await", wire)
    monkeypatch.setattr(rt, "_kas_custom_agents", _agents)
    monkeypatch.setattr(rt, "_wait_managed_mcp", AsyncMock())
    monkeypatch.setattr(rt, "evict_session", evict)
    if before is not None:
        await before(rt)
    reader_task = await _start_reader(rt)
    try:
        outcome: Any = await rt.load_session(
            "",
            _SID,
            cwd=str(tmp_path),
            agent=_AGENT,
            session_key=session_key,
            require_replay=require_replay,
            start_priority=StartPriority.FOREGROUND if own else StartPriority.BACKGROUND,
        )
    except AcpRuntimeError as exc:
        outcome = exc
    finally:
        await _stop_reader(reader_task)
    assert rt._load_replay_frames == {}
    return rt, wire, evict, outcome


@pytest.mark.usefixtures("runtime_fabric_on")
class TestALoadAsksForTheLastTurn:
    @pytest.mark.asyncio
    async def test_it_names_the_limit_and_asks_for_the_stored_record(self, monkeypatch, tmp_path):
        _rt, wire, evict, outcome = await _load(monkeypatch, tmp_path, entries=8021)

        (load,) = wire.loads()
        assert (_kiro(load)["replayLimit"], _kiro(load)["requireExisting"]) == (1, True)
        assert isinstance(outcome, AcpSessionHandle)
        assert outcome.holds_engine_state is True
        evict.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_the_load_that_parks_the_session_asks_the_same(self, monkeypatch, tmp_path):
        """It replays the conversation too, and its own missing record would be made too."""
        _rt, wire, _evict, outcome = await _load(monkeypatch, tmp_path, own=_MANY, entries=8021)

        parked, real = wire.loads()
        assert (parked["mcpServers"], "mcpServers" in _kiro(parked)["customAgents"][0]) == (
            [],
            False,
        )
        for load in (parked, real):
            assert (_kiro(load)["replayLimit"], _kiro(load)["requireExisting"]) == (1, True)
        assert _kiro(real)["customAgents"][0]["mcpServers"].keys() == _servers(_MANY).keys()
        assert isinstance(outcome, AcpSessionHandle)

    @pytest.mark.asyncio
    async def test_a_load_that_needs_no_proof_may_still_start_an_empty_record(
        self, monkeypatch, tmp_path
    ):
        """The live MCP re-inject: a session with no turn yet is loaded again as it is."""
        _rt, wire, evict, outcome = await _load(
            monkeypatch, tmp_path, require_replay=False, entries=None
        )

        (load,) = wire.loads()
        assert _kiro(load)["replayLimit"] == 1
        assert "requireExisting" not in _kiro(load)
        assert isinstance(outcome, AcpSessionHandle)
        assert outcome.holds_engine_state is False
        evict.assert_not_awaited()


@pytest.mark.usefixtures("runtime_fabric_on")
class TestTheHistoryCameBack:
    @pytest.mark.asyncio
    async def test_older_entries_alone_prove_it(self, monkeypatch, tmp_path):
        """A last turn that shows nothing (a turn cut off at its start) replays no frame."""
        _rt, _wire, evict, outcome = await _load(monkeypatch, tmp_path, entries=5, shown=0)

        assert isinstance(outcome, AcpSessionHandle)
        assert outcome.holds_engine_state is True
        evict.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_the_frames_of_a_one_turn_chat_prove_it(self, monkeypatch, tmp_path):
        """A chat of one turn has no older entry to count."""
        _rt, _wire, evict, outcome = await _load(monkeypatch, tmp_path, entries=2, shown=2)

        assert isinstance(outcome, AcpSessionHandle)
        assert outcome.holds_engine_state is True
        evict.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("knows_fields", [True, False], ids=["known", "ignored"])
    async def test_an_emptied_history_is_refused(self, monkeypatch, tmp_path, knows_fields):
        """Emptied, cut away or deleted beside its record: the engine answers as if fine."""
        _rt, _wire, evict, outcome = await _load(
            monkeypatch, tmp_path, entries=0, knows_fields=knows_fields
        )

        assert isinstance(outcome, AcpResumeNotRestored)
        evict.assert_awaited_once_with(_SID)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "meta",
        [
            {},
            {"replayWindow": None},
            {"replayWindow": {"hasMore": True}},
            {"replayWindow": {"remainingOlder": 0}},
            {"replayWindow": {"remainingOlder": -1}},
            {"replayWindow": {"remainingOlder": True}},
            {"replayWindow": {"remainingOlder": "7"}},
            {"replayWindow": {"remainingOlder": 1.5}},
            "replayWindow",
        ],
    )
    async def test_what_is_no_count_of_entries_proves_nothing(self, monkeypatch, tmp_path, meta):
        _rt, _wire, evict, outcome = await _load(monkeypatch, tmp_path, entries=0, meta=meta)

        assert isinstance(outcome, AcpResumeNotRestored)
        evict.assert_awaited_once_with(_SID)

    @pytest.mark.asyncio
    async def test_an_engine_that_knows_no_limit_replays_everything(self, monkeypatch, tmp_path):
        rt, _wire, evict, outcome = await _load(
            monkeypatch, tmp_path, entries=40, knows_fields=False
        )

        assert isinstance(outcome, AcpSessionHandle)
        assert outcome.holds_engine_state is True
        assert rt.unrouted_child_frames() == 0  # read as replay, none as a lost update
        evict.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_missing_record_ends_the_re_open_with_its_first_request(
        self, monkeypatch, tmp_path
    ):
        """Nothing is made under the id, nothing is held, and no second load is sent."""
        rt, wire, evict, outcome = await _load(monkeypatch, tmp_path, own=_MANY, entries=None)

        assert isinstance(outcome, AcpRuntimeError)
        assert f"Session '{_SID}' not found" in str(outcome)
        assert [method for method, _params in wire.sent] == [METHOD_SESSION_LOAD]
        assert rt._parked_copies == set()
        evict.assert_not_awaited()


class TestWithTheFabricOff:
    @pytest.mark.asyncio
    async def test_the_request_and_the_proof_are_mains(
        self, monkeypatch, tmp_path, runtime_fabric_off
    ):
        _rt, wire, evict, outcome = await _load(
            monkeypatch,
            tmp_path,
            own=_MANY,
            entries=0,
            meta={"replayWindow": {"hasMore": True, "remainingOlder": 9}},
        )

        assert len(wire.loads()) == 2
        for load in wire.loads():
            assert not {"replayLimit", "requireExisting"} & set(_kiro(load))
        # Only a replayed turn proves history here, whatever the answer counts.
        assert isinstance(outcome, AcpResumeNotRestored)
        evict.assert_awaited_once_with(_SID)


def test_another_harness_is_sent_what_it_always_was():
    from kiro_crew.acp.load_replay_fabric import last_turn_only

    request = {"sessionId": _SID, "_meta": {"kiro": {"customAgents": []}}}
    load, parking = last_turn_only(ACP_BACKEND_CLAUDE, request, None, must_exist=True)
    assert (load is request, parking) == (True, None)


def test_the_callers_request_is_left_as_it_was():
    from kiro_crew.acp.load_replay_fabric import last_turn_only

    request = {"sessionId": _SID, "_meta": {"kiro": {"customAgents": []}}}
    load, _parking = last_turn_only(ACP_BACKEND_KAS, request, None, must_exist=True)
    assert _kiro(load) == {"customAgents": [], "replayLimit": 1, "requireExisting": True}
    assert _kiro(request) == {"customAgents": []}


class TestTheRefusedIdIsRemembered:
    """A prefetch of an id that came back with no history is not started a second time."""

    async def _resume(self, error: Exception) -> tuple[Any, str]:
        with patch("kiro_crew.providers.acp.AcpClient"):
            provider = AcpProvider(acp_backend=ACP_BACKEND_KAS)
        provider._client = MagicMock()
        provider._client.backend = ACP_BACKEND_KAS
        runtime = MagicMock()
        runtime.acp_backend = ACP_BACKEND_KAS
        runtime.is_alive.return_value = True
        runtime.load_session = AsyncMock(side_effect=error)
        got = await provider._load_session_with_retry(
            runtime, "", _SID, None, None, require_replay=True
        )
        assert runtime.load_session.await_count == 1
        return got, provider._resume_refused_sid

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("answer", "remembered"),
        [
            ({"code": -32000, "message": f"Session '{_SID}' not found"}, _SID),
            ({"code": -32000, "message": "Session 'another' not found"}, ""),
            ({"code": -32000, "message": "Authentication required"}, ""),
            ({"code": -32603, "message": "Internal error"}, ""),
            ("Session not found", ""),
        ],
        ids=["no-record", "another-id", "sign-in", "damaged-record", "no-frame"],
    )
    async def test_a_missing_record_is_a_refusal_and_any_other_failure_is_not(
        self, runtime_fabric_on, answer, remembered
    ):
        assert await self._resume(_runtime_rpc_exception(answer)) == (None, remembered)

    @pytest.mark.asyncio
    async def test_with_the_fabric_off_only_mains_own_refusal_counts(self, runtime_fabric_off):
        missing = {"code": -32000, "message": f"Session '{_SID}' not found"}
        assert await self._resume(_runtime_rpc_exception(missing)) == (None, "")
        assert await self._resume(AcpResumeNotRestored("replayed no turn")) == (None, _SID)
