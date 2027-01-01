"""How much of a stored conversation a Kiro Agent load replays, with the Runtime Fabric on.

Every replayed frame is read and dropped on the event loop, so a load asks the engine for
the last turn alone. Pinned here: both loads of a re-open ask for that and for nothing else, a
frame of that turn proves that the history came back and its absence that it did not, an
engine that does not know the field still works, and with the fabric off the request is
main's. The engine's side was measured on the real one: it replays from the start of the last
turn, always shows a frame of it, and shows none for an emptied or a missing history.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from acp_runtime_helpers import _fast_no_report_ceiling  # noqa: F401
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _drain, _feed, _make_runtime, _start_reader, _stop_reader

from kiro_crew.acp import runtime as runtime_facade
from kiro_crew.acp.harness import SessionExtras
from kiro_crew.acp.kas_settings_mcp import stamp_settings_mcp
from kiro_crew.acp.session_handle import AcpRuntimeError, AcpSessionHandle
from kiro_crew.acp.session_handle_runtime_contract import AcpResumeNotRestored
from kiro_crew.acp.types import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_KAS,
    METHOD_SESSION_LOAD,
    METHOD_SET_MODE,
)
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

    *entries* is how many entries the stored conversation has; the engine makes a new, empty
    record under an id it has none of. *shown* is how many frames the last turn replays.
    *knows_limit* is False for an engine that does not read ``replayLimit``.
    """

    def __init__(self, reader, *, entries: int, shown: int = 1, knows_limit: bool = True) -> None:
        self.reader = reader
        self.entries = entries
        self.shown = shown
        self.knows_limit = knows_limit
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.mode = _AGENT

    async def __call__(self, method: str, params: dict[str, Any], timeout=None, **_kw) -> dict:
        self.sent.append((method, params))
        if method == METHOD_SET_MODE:
            self.mode = params["modeId"]
        if method != METHOD_SESSION_LOAD:
            return {}
        kiro = params["_meta"]["kiro"]
        limited = self.knows_limit and "replayLimit" in kiro
        replayed = min(self.entries, self.shown) if limited else self.entries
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
        if limited:
            older = self.entries - replayed
            answer["_meta"] = {"replayWindow": {"hasMore": older > 0, "remainingOlder": older}}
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
    async def test_the_load_that_parks_the_session_asks_for_it_too(self, monkeypatch, tmp_path):
        _rt, wire, _evict, outcome = await _load(monkeypatch, tmp_path, own=_MANY, entries=8021)

        parked, real = wire.loads()
        assert (parked["mcpServers"], "mcpServers" in _kiro(parked)["customAgents"][0]) == (
            [],
            False,
        )
        assert _kiro(real)["customAgents"][0]["mcpServers"].keys() == _servers(_MANY).keys()
        for load in (parked, real):
            assert _kiro(load)["replayLimit"] == 1
            # With this the engine refuses a conversation whose session file alone is lost.
            assert "requireExisting" not in _kiro(load)
        assert isinstance(outcome, AcpSessionHandle)

    @pytest.mark.asyncio
    async def test_a_load_that_needs_no_proof_asks_for_it_too(self, monkeypatch, tmp_path):
        """The live MCP re-inject: a session with no turn yet is loaded again as it is."""
        _rt, wire, evict, outcome = await _load(
            monkeypatch, tmp_path, require_replay=False, entries=0
        )

        (load,) = wire.loads()
        assert _kiro(load)["replayLimit"] == 1
        assert isinstance(outcome, AcpSessionHandle)
        assert outcome.holds_engine_state is False
        evict.assert_not_awaited()


@pytest.mark.usefixtures("runtime_fabric_on")
class TestTheHistoryCameBack:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(("entries", "shown"), [(8021, 1), (2, 2)], ids=["long", "one-turn"])
    async def test_a_frame_of_the_last_turn_proves_it(self, monkeypatch, tmp_path, entries, shown):
        _rt, _wire, evict, outcome = await _load(
            monkeypatch, tmp_path, entries=entries, shown=shown
        )

        assert isinstance(outcome, AcpSessionHandle)
        assert outcome.holds_engine_state is True
        evict.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("knows_limit", [True, False], ids=["known", "ignored"])
    async def test_an_emptied_or_missing_history_is_refused(
        self, monkeypatch, tmp_path, knows_limit
    ):
        """The engine answers as if all was fine, and has made an empty record."""
        _rt, _wire, evict, outcome = await _load(
            monkeypatch, tmp_path, entries=0, knows_limit=knows_limit
        )

        assert isinstance(outcome, AcpResumeNotRestored)
        evict.assert_awaited_once_with(_SID)

    @pytest.mark.asyncio
    async def test_an_engine_that_knows_no_limit_replays_everything(self, monkeypatch, tmp_path):
        rt, _wire, evict, outcome = await _load(
            monkeypatch, tmp_path, entries=40, knows_limit=False
        )

        assert isinstance(outcome, AcpSessionHandle)
        assert outcome.holds_engine_state is True
        assert rt.unrouted_child_frames() == 0  # read as replay, none as a lost update
        evict.assert_not_awaited()


@pytest.mark.asyncio
async def test_with_the_fabric_off_the_requests_are_mains(
    monkeypatch, tmp_path, runtime_fabric_off
):
    _rt, wire, _evict, outcome = await _load(monkeypatch, tmp_path, own=_MANY, entries=3)

    assert len(wire.loads()) == 2
    assert not any("replayLimit" in _kiro(load) for load in wire.loads())
    assert isinstance(outcome, AcpSessionHandle)


def test_another_harness_is_sent_what_it_always_was():
    from kiro_crew.acp.load_replay_fabric import last_turn_only

    request = {"sessionId": _SID, "_meta": {"kiro": {"customAgents": []}}}
    load, parking = last_turn_only(ACP_BACKEND_CLAUDE, request, None)
    assert (load is request, parking) == (True, None)


def test_the_callers_request_is_left_as_it_was():
    from kiro_crew.acp.load_replay_fabric import last_turn_only

    request = {"sessionId": _SID, "_meta": {"kiro": {"customAgents": []}}}
    load, _parking = last_turn_only(ACP_BACKEND_KAS, request, None)
    assert _kiro(load) == {"customAgents": [], "replayLimit": 1}
    assert _kiro(request) == {"customAgents": []}
