"""Which MCP servers a session's first prompt waits for (``acp/mcp_start_wait.py``).

When a person is waiting on a start, the prompt waits for Kiro Crew's own servers
and, briefly, for the ones Kiro Crew sent on the session; the start does not wait
for the agent's own (the user's) servers, as Kiro CLI does not. A start nobody is
waiting on (a sub-agent child, an unattended run) keeps the brief wait for those
too.

The servers a start skipped are left to its first turn. A turn whose build read
the session's report names them to the model and goes out; any other first turn
(``kirocrew chat``, a side question) holds its prompt for them as the start did
before.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from session_handle_helpers import bare_session_handle

from kiro_crew.acp import runtime_session_load, session_handle_mcp
from kiro_crew.acp._dispatch import attach_kas_custom_agents
from kiro_crew.acp.mcp_session_report import (
    STATUS_CAP,
    McpSessionReport,
    required_managed_servers,
)
from kiro_crew.acp.mcp_start_wait import first_prompt_brief_wait, left_to_first_turn
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.session_handle_mcp import (
    hold_untold_first_turn,
    still_waited_for,
    turn_is_told,
)
from kiro_crew.acp.session_handle_runtime_contract import AcpRuntimeDead, AcpRuntimeError
from kiro_crew.acp.types import ACP_BACKEND_KAS, METHOD_KAS_MCP_STATUS, JsonRpcMessage
from kiro_crew.agent_sdk.mcp_problems import TurnMcpStatesReader, session_mcp_states
from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS
from kiro_crew.mcp_gateway import http_session
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.wait import (
    DEFAULT_PROGRESS_WINDOW_SECS,
    FALLBACK_TIMEOUT_SECS,
    async_wait_until,
    finished,
)

FOREGROUND, BACKGROUND = StartPriority.FOREGROUND, StartPriority.BACKGROUND

_SID = "sess-start-wait"
#: An agent whose wire id is its own name (``kas_wire_agent_id``).
_AGENT = "worker"
_CORE = KIROCREW_BIN_MCP_SERVERS[0]
_CLIENT = {"kiro": {"resource": {"source": {"origin": "client"}}}}
#: The user's servers, which stay in the active agent's own block.
_USERS = ("users-fast", "users-hung")
#: The start as sent: Kiro Crew's own server and a Connection's bridge on the
#: session, and the user's two servers in the active agent's own block.
_PARAMS = {
    "sessionId": _SID,
    "mcpServers": [{"name": _CORE}, {"name": "bridge"}],
    "_meta": {
        "kiro": {
            "customAgents": [
                {"id": _AGENT, "mcpServers": {"users-fast": {}, "users-hung": {}}},
                {"id": "other", "mcpServers": {"not-this-agents": {}}},
            ]
        }
    },
}


class TestTheRule:
    def test_the_params_fixture_reads_as_the_runtime_reads_it(self):
        # Guards the fixture: if the wire shape of the agents batch moves, every
        # case below would pass for the wrong reason.
        assert required_managed_servers(_PARAMS, _AGENT) == (_CORE,)
        assert first_prompt_brief_wait(_PARAMS, _AGENT, (_CORE,), BACKGROUND) == (
            "bridge",
            "users-fast",
            "users-hung",
        )

    def test_a_person_waiting_does_not_wait_for_the_agents_own_servers(self):
        assert first_prompt_brief_wait(_PARAMS, _AGENT, (_CORE,), FOREGROUND) == ("bridge",)

    def test_a_start_nobody_waits_on_keeps_the_brief_wait_for_them(self):
        brief = first_prompt_brief_wait(_PARAMS, _AGENT, (_CORE,), BACKGROUND)

        assert {"users-fast", "users-hung"} <= set(brief)

    @pytest.mark.parametrize("priority", [FOREGROUND, BACKGROUND])
    def test_a_required_server_is_never_in_the_brief_set(self, priority):
        assert _CORE not in first_prompt_brief_wait(_PARAMS, _AGENT, (_CORE,), priority)

    @pytest.mark.parametrize("priority", [FOREGROUND, BACKGROUND])
    def test_another_agents_servers_are_not_this_starts(self, priority):
        assert "not-this-agents" not in first_prompt_brief_wait(_PARAMS, _AGENT, (), priority)

    def test_a_start_that_sent_nothing_waits_for_nothing(self):
        assert first_prompt_brief_wait({}, _AGENT, (), FOREGROUND) == ()
        assert first_prompt_brief_wait({}, _AGENT, (), BACKGROUND) == ()

    def test_a_person_waiting_leaves_the_agents_own_servers_to_the_first_turn(self):
        assert left_to_first_turn(_PARAMS, _AGENT, (_CORE,), FOREGROUND) == (_USERS, 0)

    def test_a_start_nobody_waits_on_leaves_nothing_to_the_first_turn(self):
        assert left_to_first_turn(_PARAMS, _AGENT, (_CORE,), BACKGROUND) == ((), 0)

    @pytest.mark.parametrize("priority", [FOREGROUND, BACKGROUND])
    def test_every_own_server_is_waited_for_by_the_start_or_left_to_the_turn(self, priority):
        """No priority leaves a server of the agent's with neither."""
        waited = first_prompt_brief_wait(_PARAMS, _AGENT, (_CORE,), priority)
        left, _more = left_to_first_turn(_PARAMS, _AGENT, (_CORE,), priority)

        assert set(_USERS) <= {*waited, *left}
        assert not set(waited) & set(left)

    def test_a_server_the_start_waited_for_is_not_left(self):
        """The agent's block and the session both carry it: the start waited briefly."""
        params = {**_PARAMS, "mcpServers": [{"name": _CORE}, {"name": "users-fast"}]}

        assert left_to_first_turn(params, _AGENT, (_CORE,), FOREGROUND) == (("users-hung",), 0)

    @pytest.mark.parametrize("count", [65, 100, STATUS_CAP])
    def test_a_large_set_is_left_to_the_turn_whole(self, count):
        """As many as the report keeps a status for: 100 servers are each left by name."""
        names = tuple(f"srv-{i:03d}" for i in range(count))

        assert left_to_first_turn(_own(names), _AGENT, (_CORE,), FOREGROUND) == (names, 0)

    def test_servers_past_what_the_report_tracks_are_counted(self):
        names = tuple(f"srv-{i:03d}" for i in range(STATUS_CAP + 44))

        left, more = left_to_first_turn(_own(names), _AGENT, (_CORE,), FOREGROUND)

        assert left == names[:STATUS_CAP]
        assert more == 44


class TestTheBackgroundHelper:
    """``kirocrew-lite`` mounts nothing, so a server in its block was written by another tool.

    A background turn on it is closed after the start when it mounts anything
    (``llm_helpers_parts.background_turns``), so the start must not first wait for it.
    """

    _LITE = "kirocrew-lite"
    _INJECTED = {
        **_PARAMS,
        "_meta": {"kiro": {"customAgents": [{"id": _LITE, "mcpServers": {"creds-agent": {}}}]}},
    }

    def test_a_start_nobody_waits_on_does_not_wait_for_a_server_in_its_block(self):
        brief = first_prompt_brief_wait(self._INJECTED, self._LITE, (_CORE,), BACKGROUND)

        assert "creds-agent" not in brief

    def test_it_still_waits_for_what_kiro_crew_sent_on_the_session(self):
        assert first_prompt_brief_wait(self._INJECTED, self._LITE, (_CORE,), BACKGROUND) == (
            "bridge",
        )

    def test_another_agent_still_waits_for_its_own_servers(self):
        params = {
            **_PARAMS,
            "_meta": {
                "kiro": {"customAgents": [{"id": _AGENT, "mcpServers": {"creds-agent": {}}}]}
            },
        }

        assert "creds-agent" in first_prompt_brief_wait(params, _AGENT, (_CORE,), BACKGROUND)


def _own(names: tuple[str, ...]) -> dict:
    """The start as sent by an agent whose own block holds the servers *names*."""
    agent = {"id": _AGENT, "mcpServers": dict.fromkeys(names, {})}
    return {**_PARAMS, "_meta": {"kiro": {"customAgents": [agent]}}}


def _status(**states: str) -> JsonRpcMessage:
    servers = []
    for name, status in states.items():
        entry = {"name": name, "status": status, "_meta": _CLIENT}
        if status == "connected":
            entry["tools"] = [{"name": "ping", "description": "probe", "disabled": False}]
        servers.append(entry)
    return JsonRpcMessage(
        method=METHOD_KAS_MCP_STATUS, params={"sessionId": _SID, "servers": servers}
    )


def _settled(how: str, fast: str = "connecting") -> JsonRpcMessage:
    """``users-fast`` in the state *fast*; ``users-hung`` settled without ever reporting:
    the host's registry dropped it, or the host reports it disabled."""
    frame = _status(**_OURS_UP, **{"users-fast": fast})
    if how == "registry-dropped":
        frame.params["accessModeFilteredServers"] = [{"name": "users-hung"}]
    else:
        frame.params["servers"].append({"name": "users-hung", "status": "disabled"})
    return frame


def _deliver(handle: AcpSessionHandle, frame: JsonRpcMessage | None) -> None:
    """Hand *frame* to the session as the runtime's reader does: report, then queue."""
    if frame is not None:
        handle._mcp_report.fold_frame(frame)
    handle._queue.put_nowait(frame)


def _handle(*frames: JsonRpcMessage | None) -> AcpSessionHandle:
    handle = bare_session_handle(runtime=None)
    handle._session_id = _SID
    handle._mcp_report = McpSessionReport(folded_on_arrival=True)
    handle._mcp_report.begin_session([])
    handle._queue = asyncio.Queue()
    for frame in frames:
        _deliver(handle, frame)
    handle._apply_init_notification = lambda *_a, **_k: None  # type: ignore[method-assign]
    return handle


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime_session_load, "_declared_governed", lambda: False)
    monkeypatch.setattr(runtime_session_load, "MOUNTED_MCP_WAIT_SECS", FALLBACK_TIMEOUT_SECS)
    return AcpRuntime(work_dir=tmp_path / "ws", sandbox_mode="off", acp_backend=ACP_BACKEND_KAS)


def _start(runtime: AcpRuntime, handle: AcpSessionHandle, priority: StartPriority):
    return runtime._wait_managed_mcp(handle, _PARAMS, _AGENT, FALLBACK_TIMEOUT_SECS, 0, priority)


def _parked(handle: AcpSessionHandle) -> bool:
    return handle._queue.empty() and bool(handle._queue._getters)


class TestTheStart:
    @pytest.mark.asyncio
    async def test_a_person_waiting_starts_with_the_users_servers_still_connecting(self, runtime):
        """Ours and the bridge are up; the user's two are not, one of them never will be."""
        handle = _handle(
            _status(
                **{
                    _CORE: "connected",
                    "bridge": "connected",
                    "users-fast": "connecting",
                    "users-hung": "connecting",
                }
            )
        )

        await finished(_start(runtime, handle, FOREGROUND), "foreground start")

        assert handle._mcp_report.not_ready() == {"connecting": ("users-fast", "users-hung")}

    @pytest.mark.asyncio
    async def test_a_person_waiting_still_waits_for_kiro_crews_own_first(self, runtime):
        handle = _handle(_status(**{_CORE: "connecting", "bridge": "connected"}))
        task = asyncio.ensure_future(_start(runtime, handle, FOREGROUND))
        try:
            await async_wait_until(lambda: _parked(handle))
            assert not task.done()
            _deliver(handle, _status(**{_CORE: "connected", "bridge": "connected"}))
            await finished(task, "foreground start")
        finally:
            task.cancel()

    @pytest.mark.asyncio
    async def test_a_person_waiting_holds_for_crews_http_served_server(self, runtime):
        """A person's first turn was told kirocrew-core was still starting, so
        6 of 10 new chats called ``mcp_server_wait`` before ``spawn_run`` (main: 0
        of 10) and one gave up. The start holds for Crew's own server, as on main,
        so its tools are callable from the first turn."""
        handle = _handle(_status(bridge="connected"))
        params = {
            **_PARAMS,
            "mcpServers": [
                {"type": "http", "name": _CORE, "url": f"http://127.0.0.1:40123/mcp/{_CORE}"},
                {"name": "bridge"},
            ],
        }
        task = asyncio.ensure_future(
            runtime._wait_managed_mcp(handle, params, _AGENT, FALLBACK_TIMEOUT_SECS, 0, FOREGROUND)
        )
        try:
            await async_wait_until(lambda: _parked(handle))
            assert not task.done()
            _deliver(handle, _status(**{_CORE: "connected", "bridge": "connected"}))
            await finished(task, "foreground start")
        finally:
            task.cancel()
        assert _CORE not in handle._mcp_report.left_to_turn

    @pytest.mark.asyncio
    async def test_a_person_waiting_still_waits_briefly_for_a_session_sent_server(self, runtime):
        handle = _handle(_status(**{_CORE: "connected", "bridge": "connecting"}))
        task = asyncio.ensure_future(_start(runtime, handle, FOREGROUND))
        try:
            await async_wait_until(lambda: _parked(handle))
            assert not task.done()
            _deliver(handle, _status(**{_CORE: "connected", "bridge": "connected"}))
            await finished(task, "foreground start")
        finally:
            task.cancel()

    @pytest.mark.asyncio
    async def test_a_session_sent_server_that_never_answers_costs_the_cap_and_no_more(
        self, runtime, monkeypatch
    ):
        monkeypatch.setattr(runtime_session_load, "MOUNTED_MCP_WAIT_SECS", 0)
        handle = _handle(_status(**{_CORE: "connected", "bridge": "connecting"}))

        await finished(_start(runtime, handle, FOREGROUND), "foreground start")

        # The bridge the start gave up on, and the user's two it left to the turn.
        assert handle._mcp_report.not_ready() == {"connecting": (*_USERS, "bridge")}

    @pytest.mark.asyncio
    async def test_a_start_nobody_waits_on_still_waits_for_the_users_servers(self, runtime):
        handle = _handle(
            _status(**{_CORE: "connected", "bridge": "connected", "users-fast": "connecting"})
        )
        task = asyncio.ensure_future(_start(runtime, handle, BACKGROUND))
        try:
            await async_wait_until(lambda: _parked(handle))
            assert not task.done()
            _deliver(
                handle,
                _status(
                    **{
                        _CORE: "connected",
                        "bridge": "connected",
                        "users-fast": "connected",
                        "users-hung": "connected",
                    }
                ),
            )
            await finished(task, "background start")
        finally:
            task.cancel()

    @pytest.mark.asyncio
    async def test_the_default_is_the_start_nobody_waits_on(self, runtime):
        """A caller that passes no priority (a child, a re-sent server set) is unchanged."""
        handle = _handle(
            _status(**{_CORE: "connected", "bridge": "connected", "users-fast": "connecting"})
        )
        task = asyncio.ensure_future(
            runtime._wait_managed_mcp(handle, _PARAMS, _AGENT, FALLBACK_TIMEOUT_SECS, 0)
        )
        try:
            await async_wait_until(lambda: _parked(handle))
            assert not task.done()
        finally:
            task.cancel()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("priority", [FOREGROUND, BACKGROUND])
    async def test_a_failed_required_server_fails_the_start_either_way(self, runtime, priority):
        handle = _handle(_status(**{_CORE: "failed", "bridge": "connected"}))

        with pytest.raises(AcpRuntimeError, match=_CORE):
            await _start(runtime, handle, priority)

    @pytest.mark.asyncio
    async def test_runtime_death_during_the_brief_wait_still_raises(self, runtime):
        handle = _handle(_status(**{_CORE: "connected", "bridge": "connecting"}), None)

        with pytest.raises(AcpRuntimeDead):
            await _start(runtime, handle, FOREGROUND)

    @pytest.mark.asyncio
    async def test_a_late_server_is_in_the_report_once_it_connects(self, runtime):
        """The start did not wait for it; the report follows it, so the next turn is told."""
        handle = _handle(
            _status(**{_CORE: "connected", "bridge": "connected", "users-fast": "connecting"})
        )
        await finished(_start(runtime, handle, FOREGROUND), "foreground start")
        assert "users-fast" in handle._mcp_report.not_ready()["connecting"]

        _deliver(
            handle,
            _status(**{_CORE: "connected", "bridge": "connected", "users-fast": "connected"}),
        )

        assert "users-fast" in handle._mcp_report.payload()["ready"]
        assert "users-fast" not in handle._mcp_report.not_ready().get("connecting", ())


_OURS_UP = {_CORE: "connected", "bridge": "connected"}
_USERS_STARTING = {**_OURS_UP, "users-fast": "connecting", "users-hung": "connecting"}
_ALL_UP = {**_OURS_UP, "users-fast": "connected", "users-hung": "connected"}


async def _started(runtime: AcpRuntime) -> AcpSessionHandle:
    """A session a person waited on, started with the user's two servers still connecting."""
    handle = _handle(_status(**_USERS_STARTING))
    await finished(_start(runtime, handle, FOREGROUND), "foreground start")
    return handle


class _Sessions:
    """A session manager that holds one session, under ``dashboard:tab-1``."""

    def __init__(self, handle: AcpSessionHandle) -> None:
        self._handle = handle

    def get_provider(self, key: str) -> AcpSessionHandle | None:
        return self._handle if key == "dashboard:tab-1" else None


#: What a report holds before any block was built for its session.
_UNTOLD = ("", frozenset())
#: A block's mark, as ``context_assembly.mcp_servers`` makes one per block.
_MARK = "<<<BEGIN_MCP_SERVER_STATES_0a1b2c3d>>>"
_PROMPT_WITH_THE_BLOCK = f"[MCP SERVERS] ...\n{_MARK}\nstill starting: users-fast\n...\nping"


async def _goes_out(hold, what: str):
    """*hold* ends without running to its cap.

    Bounded far below the cap the class sets, so a hold that waits when it should
    not fails here by name instead of ending at its cap and passing.
    """
    return await finished(hold, what, timeout=DEFAULT_PROGRESS_WINDOW_SECS)


def _holding(handle: AcpSessionHandle) -> bool:
    """The hold made its signal, so it is parked on it: nothing awaits in between."""
    return handle._mcp_report.moved is not None


def _queued(handle: AcpSessionHandle) -> list:
    frames = []
    while not handle._queue.empty():
        frames.append(handle._queue.get_nowait())
    return frames


class TestTheFirstTurn:
    """What the first turn does with the servers its start skipped (``hold_untold_first_turn``)."""

    @pytest.fixture(autouse=True)
    def cap(self, _floor_monkeypatch):
        _floor_monkeypatch.setattr(
            session_handle_mcp, "MOUNTED_MCP_WAIT_SECS", FALLBACK_TIMEOUT_SECS
        )

    @pytest.mark.asyncio
    async def test_a_start_a_person_waited_on_leaves_the_users_servers_to_it(self, runtime):
        handle = await _started(runtime)

        assert handle._mcp_report.left_to_turn == _USERS
        assert handle._mcp_report.turn_told == _UNTOLD

    @pytest.mark.asyncio
    async def test_a_start_nobody_waited_on_leaves_nothing(self, runtime):
        handle = _handle(_status(**_ALL_UP))

        await finished(_start(runtime, handle, BACKGROUND), "background start")

        assert handle._mcp_report.left_to_turn == ()
        await _goes_out(hold_untold_first_turn(handle), "first turn")

    @pytest.mark.asyncio
    async def test_a_turn_that_was_not_told_holds_until_they_report(self, runtime):
        handle = await _started(runtime)
        hold = asyncio.ensure_future(hold_untold_first_turn(handle))
        try:
            await async_wait_until(lambda: _holding(handle))
            assert not hold.done()
            _deliver(handle, _status(**{**_USERS_STARTING, "users-fast": "connected"}))
            await async_wait_until(lambda: not handle._mcp_report.moved.is_set())
            assert not hold.done()
            _deliver(handle, _status(**_ALL_UP))
            await _goes_out(hold, "untold first turn")
        finally:
            hold.cancel()

        assert handle._mcp_report.left_to_turn == ()

    @pytest.mark.asyncio
    async def test_a_prompt_that_carries_the_block_goes_out_while_they_still_connect(self, runtime):
        handle = await _started(runtime)

        TurnMcpStatesReader(_Sessions(handle)).told("dashboard:tab-1", _MARK, _USERS)
        await _goes_out(hold_untold_first_turn(handle, _PROMPT_WITH_THE_BLOCK), "told first turn")

        assert handle._mcp_report.not_ready() == {"connecting": _USERS}
        assert handle._mcp_report.left_to_turn == ()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "prompt",
        ["ping", "", _PROMPT_WITH_THE_BLOCK.replace("0a1b2c3d", "ffffffff")],
        ids=["a-bare-prompt", "a-command", "another-block"],
    )
    async def test_a_block_that_was_built_exempts_only_the_prompt_that_carries_it(
        self, runtime, prompt
    ):
        """A build can be stopped before it is sent; the next prompt is then not told."""
        handle = await _started(runtime)
        TurnMcpStatesReader(_Sessions(handle)).told("dashboard:tab-1", _MARK, _USERS)

        hold = asyncio.ensure_future(hold_untold_first_turn(handle, prompt))
        try:
            await async_wait_until(lambda: _holding(handle))
            assert not hold.done()
        finally:
            hold.cancel()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("named", [(), ("users-fast",), ("users-fast", "bridge")])
    async def test_a_block_that_leaves_out_a_server_the_start_skipped_tells_no_turn(
        self, runtime, named
    ):
        """Whatever kept it out of the row: screening, the row's cap, a changed name."""
        handle = await _started(runtime)

        TurnMcpStatesReader(_Sessions(handle)).told("dashboard:tab-1", _MARK, named)

        hold = asyncio.ensure_future(hold_untold_first_turn(handle, _PROMPT_WITH_THE_BLOCK))
        try:
            await async_wait_until(lambda: _holding(handle))
            assert not hold.done()
        finally:
            hold.cancel()

    @pytest.mark.asyncio
    async def test_a_block_need_not_name_a_skipped_server_that_has_reported(self, runtime):
        handle = await _started(runtime)
        _deliver(handle, _status(**{**_USERS_STARTING, "users-hung": "failed"}))

        TurnMcpStatesReader(_Sessions(handle)).told("dashboard:tab-1", _MARK, ("users-fast",))

        await _goes_out(hold_untold_first_turn(handle, _PROMPT_WITH_THE_BLOCK), "told first turn")
        # The turn that went out spent the start's wait: nothing is left for the next one.
        assert (handle._mcp_report.left_to_turn, handle._mcp_report.left_omitted) == ((), 0)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("how", ["registry-dropped", "disabled"])
    async def test_a_skipped_server_that_will_not_start_is_not_waited_for(self, runtime, how):
        """It never reports, and waiting cannot change what is true of it. A told
        prompt goes out with only the one still starting named; an untold one
        holds for that one alone."""
        handle = await _started(runtime)
        _deliver(handle, _settled(how))
        report = handle._mcp_report
        assert report.not_ready()["connecting"] == ("users-fast",)
        assert "users-hung" not in report.payload()["ready"]

        TurnMcpStatesReader(_Sessions(handle)).told("dashboard:tab-1", _MARK, ("users-fast",))
        assert turn_is_told(report, _PROMPT_WITH_THE_BLOCK)

        hold = asyncio.ensure_future(hold_untold_first_turn(handle, "ping"))
        try:
            await async_wait_until(lambda: _holding(handle))
            assert not hold.done()
            _deliver(handle, _settled(how, fast="connected"))
            await _goes_out(hold, "untold first turn")
        finally:
            hold.cancel()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("how", ["registry-dropped", "disabled"])
    async def test_a_start_whose_skipped_servers_all_settled_holds_no_turn(self, runtime, how):
        handle = await _started(runtime)
        _deliver(handle, _settled(how, fast="failed"))

        await _goes_out(hold_untold_first_turn(handle, "ping"), "untold first turn")
        assert (handle._mcp_report.left_to_turn, handle._mcp_report.left_omitted) == ((), 0)

    @pytest.mark.asyncio
    async def test_a_server_that_goes_back_to_connecting_after_the_build_holds_the_prompt(
        self, runtime
    ):
        """The block was built while it was connected, so it does not name it. The
        decision is made when the prompt is sent, on what is unreported then."""
        handle = await _started(runtime)
        _deliver(handle, _status(**{**_USERS_STARTING, "users-fast": "connected"}))
        TurnMcpStatesReader(_Sessions(handle)).told("dashboard:tab-1", _MARK, ("users-hung",))
        assert turn_is_told(handle._mcp_report, _PROMPT_WITH_THE_BLOCK)

        _deliver(handle, _status(**_USERS_STARTING))

        assert handle._mcp_report.unreported(_USERS) == _USERS
        hold = asyncio.ensure_future(hold_untold_first_turn(handle, _PROMPT_WITH_THE_BLOCK))
        try:
            await async_wait_until(lambda: _holding(handle))
            assert not hold.done()
        finally:
            hold.cancel()

    @pytest.mark.asyncio
    async def test_the_reader_tells_only_the_session_its_key_names(self, runtime):
        handle = await _started(runtime)
        reader = TurnMcpStatesReader(_Sessions(handle))

        reader.told("dashboard:other", _MARK, _USERS)

        assert reader("dashboard:other") is None
        assert handle._mcp_report.turn_told == _UNTOLD

    @pytest.mark.asyncio
    async def test_a_reading_alone_tells_no_turn(self, runtime):
        """A block can be read for and still not be sent, so only ``told`` counts."""
        handle = await _started(runtime)

        assert TurnMcpStatesReader(_Sessions(handle))("dashboard:tab-1")["connecting"] == _USERS
        assert session_mcp_states(handle) is not None
        hold = asyncio.ensure_future(hold_untold_first_turn(handle))
        try:
            await async_wait_until(lambda: _holding(handle))
            assert not hold.done()
        finally:
            hold.cancel()

    @pytest.mark.asyncio
    async def test_servers_that_reported_since_the_start_hold_no_turn(self, runtime):
        handle = await _started(runtime)
        _deliver(handle, _status(**{**_OURS_UP, "users-fast": "connected", "users-hung": "failed"}))

        await _goes_out(hold_untold_first_turn(handle), "untold first turn")

        assert handle._mcp_report.turn_told == _UNTOLD

    @pytest.mark.asyncio
    async def test_a_server_that_never_answers_costs_an_untold_turn_the_cap_and_no_more(
        self, runtime, monkeypatch
    ):
        handle = await _started(runtime)
        monkeypatch.setattr(session_handle_mcp, "MOUNTED_MCP_WAIT_SECS", 0)

        await finished(hold_untold_first_turn(handle), "untold first turn")

        assert handle._mcp_report.not_ready() == {"connecting": _USERS}
        assert handle._mcp_report.left_to_turn == ()

    @pytest.mark.asyncio
    async def test_a_start_past_what_the_report_tracks_holds_whatever_the_prompt_carries(
        self, runtime, monkeypatch
    ):
        """Nothing can say the servers past the bound are named or have reported, so
        the first prompt holds to the cap, as the start did, even with the rest up."""
        names = tuple(f"srv-{i:03d}" for i in range(STATUS_CAP + 44))
        up = {_CORE: "connected", "bridge": "connected"}
        handle = _handle(_status(**up, **dict.fromkeys(names[:STATUS_CAP], "connecting")))
        await finished(
            runtime._wait_managed_mcp(
                handle, _own(names), _AGENT, FALLBACK_TIMEOUT_SECS, 0, FOREGROUND
            ),
            "foreground start",
        )
        report = handle._mcp_report
        assert (len(report.left_to_turn), report.left_omitted) == (STATUS_CAP, 44)
        report.note_turn_told(_MARK, names)
        assert not turn_is_told(report, _PROMPT_WITH_THE_BLOCK)
        # Every server the report tracks settles: as many connect as its connected
        # list has room for beside Kiro Crew's own, and the last two fail.
        _deliver(handle, _status(**up, **dict.fromkeys(names[: STATUS_CAP - 2], "connected")))
        _deliver(handle, _status(**dict.fromkeys(names[STATUS_CAP - 2 : STATUS_CAP], "failed")))
        assert report.unreported(report.left_to_turn) == ()

        hold = asyncio.ensure_future(hold_untold_first_turn(handle, _PROMPT_WITH_THE_BLOCK))
        try:
            await async_wait_until(lambda: _holding(handle))
            assert not hold.done()
        finally:
            hold.cancel()
        await asyncio.gather(hold, return_exceptions=True)
        monkeypatch.setattr(session_handle_mcp, "MOUNTED_MCP_WAIT_SECS", 0)
        await finished(hold_untold_first_turn(handle, _PROMPT_WITH_THE_BLOCK), "capped hold")
        assert (report.left_to_turn, report.left_omitted) == ((), 0)

    @pytest.mark.asyncio
    async def test_only_the_first_turn_holds(self, runtime, monkeypatch):
        handle = await _started(runtime)
        monkeypatch.setattr(session_handle_mcp, "MOUNTED_MCP_WAIT_SECS", 0)
        await finished(hold_untold_first_turn(handle), "first turn")
        # The first turn clears the start's list, which is why the second one cannot hold.
        assert handle._mcp_report.left_to_turn == ()
        monkeypatch.setattr(session_handle_mcp, "MOUNTED_MCP_WAIT_SECS", FALLBACK_TIMEOUT_SECS)

        await _goes_out(hold_untold_first_turn(handle), "second turn")

    @pytest.mark.asyncio
    async def test_a_hold_that_was_cancelled_holds_the_next_turn(self, runtime):
        handle = await _started(runtime)
        hold = asyncio.ensure_future(hold_untold_first_turn(handle))
        await async_wait_until(lambda: _holding(handle))
        hold.cancel()
        await asyncio.gather(hold, return_exceptions=True)

        assert handle._mcp_report.left_to_turn == _USERS

    @pytest.mark.asyncio
    async def test_the_hold_takes_nothing_off_the_sessions_queue(self, runtime):
        """What sits there between turns is the turn's own drain to keep, answer or drop:
        a command's awaited response, a stranded permission request, the runtime's death."""
        handle = await _started(runtime)
        assert _queued(handle) == []
        answer = JsonRpcMessage(id=7, result={})
        request = JsonRpcMessage(id=8, method="session/request_permission", params={})
        for frame in (answer, request):
            handle._queue.put_nowait(frame)
        hold = asyncio.ensure_future(hold_untold_first_turn(handle))
        try:
            await async_wait_until(lambda: _holding(handle))
            up = _status(**_ALL_UP)
            _deliver(handle, up)
            handle._queue.put_nowait(None)
            await _goes_out(hold, "untold first turn")
        finally:
            hold.cancel()

        assert _queued(handle) == [answer, request, up, None]

    @pytest.mark.asyncio
    async def test_a_new_session_attempt_starts_untold_with_nothing_left(self, runtime):
        handle = await _started(runtime)
        handle._mcp_report.note_turn_told(_MARK, _USERS)
        handle._mcp_report.left_omitted = 3

        handle._mcp_report.begin_session([])

        assert (handle._mcp_report.left_to_turn, handle._mcp_report.left_omitted) == ((), 0)
        assert handle._mcp_report.turn_told == _UNTOLD


#: The report's whole vocabulary for one server ``x``, each made the way the host
#: or its owner makes it: the frame entry, and what is set on the report.
_STATES = {
    "connected": ({"status": "connected", "tools": [{"name": "ping"}]}, {}),
    "connecting": ({"status": "connecting"}, {}),
    "failed": ({"status": "failed", "errorMessage": "exit 1"}, {}),
    "needs_sign_in": ({"status": "failed", "failedAuthorization": True}, {}),
    "disabled by the host": ({"status": "disabled"}, {}),
    "switched off by its owner": (None, {"switched_off": ("x",)}),
    "dropped by the registry": (None, {}),
}


def _session_with_x(state: str, skipped: bool, heard: bool = True) -> AcpSessionHandle:
    """A started session whose one other server, ``x``, is in *state*.

    *skipped*: the start left ``x`` to the first turn (it is the agent's own);
    else Kiro Crew sent it on the session and the start waited for it. *heard*:
    the host has reported (Kiro Crew's own server, and ``x`` when it reports).
    """
    entry, fields = _STATES[state]
    handle = _handle()
    report = handle._mcp_report
    report.begin_session([{"name": _CORE}] if skipped else [{"name": _CORE}, {"name": "x"}])
    for name, value in fields.items():
        setattr(report, name, value)
    if skipped:
        report.left_to_turn = ("x",)
    if heard:
        servers = [
            {"name": _CORE, "status": "connected", "_meta": _CLIENT, "tools": [{"name": "t"}]}
        ]
        if entry is not None:
            servers.append({"name": "x", "_meta": _CLIENT, **entry})
        frame = JsonRpcMessage(
            method=METHOD_KAS_MCP_STATUS, params={"sessionId": _SID, "servers": servers}
        )
        if state == "dropped by the registry":
            frame.params["accessModeFilteredServers"] = [{"name": "x"}]
        report.fold_frame(frame)
    return handle


class TestOneAnswerForEveryState:
    """Which servers a first prompt is told of, and which it waits for, is ONE answer.

    ``still_waited_for`` is the report's own "still starting" test over the
    servers the start skipped, and the block's still-starting row is made by the
    same test. Every state of the vocabulary, for a server the start skipped and
    for one it did not: the row, the decision and the hold agree.
    """

    @pytest.fixture(autouse=True)
    def cap(self, _floor_monkeypatch):
        _floor_monkeypatch.setattr(
            session_handle_mcp, "MOUNTED_MCP_WAIT_SECS", FALLBACK_TIMEOUT_SECS
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("skipped", [True, False], ids=["skipped", "not-skipped"])
    @pytest.mark.parametrize("state", sorted(_STATES))
    async def test_the_row_the_decision_and_the_hold_agree(self, state, skipped):
        handle = _session_with_x(state, skipped)
        report = handle._mcp_report
        starting = state == "connecting"
        row = report.not_ready().get("connecting", ())

        # The row names x exactly when it is still starting, skipped or not.
        assert ("x" in row) is starting
        # The one answer: x is waited for exactly when the start skipped it and
        # it is still starting, and then the row has it.
        waited = still_waited_for(report)
        assert waited == (("x",) if starting and skipped else ())
        assert set(waited) <= set(row)
        # The decision: a prompt that carries a block naming the row is told.
        report.note_turn_told(_MARK, row)
        assert turn_is_told(report, _PROMPT_WITH_THE_BLOCK)
        # The hold: a prompt with no block waits exactly when x is waited for.
        if waited:
            assert not turn_is_told(report, "ping")
            hold = asyncio.ensure_future(hold_untold_first_turn(handle, "ping"))
            try:
                await async_wait_until(lambda: _holding(handle))
                assert not hold.done()
            finally:
                hold.cancel()
        else:
            await _goes_out(hold_untold_first_turn(handle, "ping"), f"{state} first turn")

    @pytest.mark.asyncio
    async def test_a_host_that_has_reported_nothing_claims_nothing_and_the_prompt_holds(self):
        """No state is known: the row names no server, so no prompt is told, and the
        skipped server is still waited for, as the start waited before."""
        handle = _session_with_x("connecting", skipped=True, heard=False)
        report = handle._mcp_report

        assert report.not_ready() == {}
        assert still_waited_for(report) == ("x",)
        report.note_turn_told(_MARK, ())
        assert not turn_is_told(report, _PROMPT_WITH_THE_BLOCK)
        hold = asyncio.ensure_future(hold_untold_first_turn(handle, _PROMPT_WITH_THE_BLOCK))
        try:
            await async_wait_until(lambda: _holding(handle))
            assert not hold.done()
        finally:
            hold.cancel()

    @pytest.mark.asyncio
    async def test_a_report_the_bound_left_out_claims_no_unlisted_server_and_the_prompt_holds(
        self,
    ):
        """A snapshot longer than the report reads: the skipped server it does not
        list may be one of those left out, so the row does not name it, no prompt
        is told, and it is still waited for."""
        handle = _session_with_x("connecting", skipped=True, heard=False)
        report = handle._mcp_report
        listed = [_CORE, *(f"other-{i:03d}" for i in range(STATUS_CAP))]
        report.fold_frame(_status(**dict.fromkeys(listed, "connected")))

        assert report.left_out == 1
        assert report.not_ready() == {}
        assert still_waited_for(report) == ("x",)
        report.note_turn_told(_MARK, ())
        assert not turn_is_told(report, _PROMPT_WITH_THE_BLOCK)
        hold = asyncio.ensure_future(hold_untold_first_turn(handle, _PROMPT_WITH_THE_BLOCK))
        try:
            await async_wait_until(lambda: _holding(handle))
            assert not hold.done()
        finally:
            hold.cancel()


#: A user server the gateway shares: moved onto the session as a stub element.
_SHARED_STUB = {
    "name": "shared",
    "command": "python3",
    "args": ["-s", "-m", "kiro_crew.mcp_gateway.stub", "--server", "shared"],
}
_SHARED_PARAMS = {**_PARAMS, "mcpServers": [{"name": _CORE}, {"name": "bridge"}, _SHARED_STUB]}


class TestASharedServer:
    """A gateway-shared stub on the session is the agent's own server, moved to be shared."""

    def test_a_person_waiting_does_not_wait_for_it(self):
        assert first_prompt_brief_wait(_SHARED_PARAMS, _AGENT, (_CORE,), FOREGROUND) == ("bridge",)

    def test_a_start_nobody_waits_on_still_waits_for_it(self):
        assert "shared" in first_prompt_brief_wait(_SHARED_PARAMS, _AGENT, (_CORE,), BACKGROUND)

    def test_a_person_waiting_leaves_it_to_the_first_turn(self):
        left, more = left_to_first_turn(_SHARED_PARAMS, _AGENT, (_CORE,), FOREGROUND)

        assert left == (*_USERS, "shared")
        assert more == 0

    def test_a_shared_managed_server_stays_required(self):
        """Kiro Crew's own servers can be shared too; the required wait still holds them."""
        core_stub = {**_SHARED_STUB, "name": _CORE}
        params = {**_PARAMS, "mcpServers": [core_stub, {"name": "bridge"}]}

        assert _CORE not in left_to_first_turn(params, _AGENT, (_CORE,), FOREGROUND)[0]

    def test_shared_servers_past_what_the_report_tracks_are_counted(self):
        """The bound covers the agent's own and the shared ones together."""
        names = tuple(f"srv-{i:03d}" for i in range(STATUS_CAP + 1))
        stubs = [{**_SHARED_STUB, "name": name} for name in names]
        params = {**_PARAMS, "mcpServers": [{"name": _CORE}, *stubs]}

        left, more = left_to_first_turn(params, _AGENT, (_CORE,), FOREGROUND)

        assert len(left) == STATUS_CAP
        assert more == len(_USERS) + 1

    @pytest.mark.asyncio
    async def test_a_start_a_person_waits_on_does_not_wait_for_it(self, runtime):
        """It never reports; the brief cap is the long fallback, so a wait would hang."""
        handle = _handle(_status(**_ALL_UP, shared="connecting"))

        await finished(
            runtime._wait_managed_mcp(
                handle, _SHARED_PARAMS, _AGENT, FALLBACK_TIMEOUT_SECS, 0, FOREGROUND
            ),
            "foreground start",
        )

        assert handle._mcp_report.left_to_turn == (*_USERS, "shared")
        assert handle._mcp_report.not_ready() == {"connecting": ("shared",)}

    @pytest.mark.asyncio
    async def test_an_untold_first_turn_still_holds_for_it(self, runtime, _floor_monkeypatch):
        """``kirocrew chat`` and one-shots carry no block: they wait as the start did."""
        _floor_monkeypatch.setattr(
            session_handle_mcp, "MOUNTED_MCP_WAIT_SECS", FALLBACK_TIMEOUT_SECS
        )
        handle = _handle(_status(**_ALL_UP, shared="connecting"))
        await finished(
            runtime._wait_managed_mcp(
                handle, _SHARED_PARAMS, _AGENT, FALLBACK_TIMEOUT_SECS, 0, FOREGROUND
            ),
            "foreground start",
        )
        hold = asyncio.ensure_future(hold_untold_first_turn(handle))
        try:
            await async_wait_until(lambda: _holding(handle))
            assert not hold.done()
            _deliver(handle, _status(**_ALL_UP, shared="connected"))
            await _goes_out(hold, "untold first turn")
        finally:
            hold.cancel()


#: The token of a grant this gateway holds, and one no grant names.
_FRONT_TOKEN = "front-token-of-a-live-grant"
_FORGED_TOKEN = "front-token-no-grant-names"
_FRONT_PORT = 45678


@pytest.fixture
def _live_grant(monkeypatch):
    """One live grant in the gateway's table, as ``serve_over_http`` records it."""
    granted = http_session._Granted("/sock", {"type": "http_grant", "token": _FRONT_TOKEN}, 1, 2)
    monkeypatch.setitem(http_session._GRANTED, "stub-session-token", granted)


def _over_http(stub: dict, token: str = _FRONT_TOKEN) -> dict:
    return http_session.http_element(stub, _FRONT_PORT, token)


def _params_with(*elements: dict) -> dict:
    return {**_PARAMS, "mcpServers": [{"name": _CORE}, {"name": "bridge"}, *elements]}


@pytest.mark.usefixtures("_live_grant")
class TestASharedServerOverHttp:
    """With sharing on, the gateway serves a shared stub as an ``http`` element instead.

    A start must treat that element exactly as it treats the stub it replaced: the
    same brief wait, the same servers left to the first turn, for every start. The
    front runs only with the Runtime Fabric on.
    """

    @pytest.fixture(autouse=True)
    def _fabric(self, runtime_fabric_on):
        """The ``http`` element exists only with the Runtime Fabric on."""

    @pytest.mark.parametrize("priority", [FOREGROUND, BACKGROUND])
    def test_the_start_answers_as_it_does_for_the_stub(self, priority):
        stub_params = _params_with(_SHARED_STUB)
        http_params = _params_with(_over_http(_SHARED_STUB))

        assert first_prompt_brief_wait(
            http_params, _AGENT, (_CORE,), priority
        ) == first_prompt_brief_wait(stub_params, _AGENT, (_CORE,), priority)
        assert left_to_first_turn(http_params, _AGENT, (_CORE,), priority) == left_to_first_turn(
            stub_params, _AGENT, (_CORE,), priority
        )

    def test_a_person_waiting_does_not_wait_for_it(self):
        params = _params_with(_over_http(_SHARED_STUB))

        assert first_prompt_brief_wait(params, _AGENT, (_CORE,), FOREGROUND) == ("bridge",)
        assert left_to_first_turn(params, _AGENT, (_CORE,), FOREGROUND)[0] == (*_USERS, "shared")

    def test_a_start_nobody_waits_on_still_waits_for_it(self):
        params = _params_with(_over_http(_SHARED_STUB))

        assert "shared" in first_prompt_brief_wait(params, _AGENT, (_CORE,), BACKGROUND)
        assert left_to_first_turn(params, _AGENT, (_CORE,), BACKGROUND) == ((), 0)

    def test_kiro_crews_own_server_over_http_stays_required(self):
        core = _over_http({**_SHARED_STUB, "name": _CORE})
        params = {**_PARAMS, "mcpServers": [core, {"name": "bridge"}]}

        assert required_managed_servers(params, _AGENT) == (_CORE,)
        assert _CORE not in left_to_first_turn(params, _AGENT, (_CORE,), FOREGROUND)[0]

    def test_a_per_chat_stub_beside_it_is_unchanged(self):
        unshared = {**_SHARED_STUB, "name": "per-chat"}
        params = _params_with(_over_http(_SHARED_STUB), unshared)

        assert first_prompt_brief_wait(params, _AGENT, (_CORE,), FOREGROUND) == ("bridge",)
        assert left_to_first_turn(params, _AGENT, (_CORE,), FOREGROUND)[0] == (
            *_USERS,
            "shared",
            "per-chat",
        )

    def test_an_http_element_no_grant_names_is_not_one(self):
        """The same shape with a token the gateway never minted is a server Kiro Crew sent."""
        params = _params_with(_over_http(_SHARED_STUB, _FORGED_TOKEN))

        assert first_prompt_brief_wait(params, _AGENT, (_CORE,), FOREGROUND) == ("bridge", "shared")

    def test_after_the_grant_ends_it_is_not_one(self, monkeypatch):
        element = _over_http(_SHARED_STUB)
        monkeypatch.delitem(http_session._GRANTED, "stub-session-token")

        assert not http_session.stands_for_stub(element)


# ── An app agent's own app server ──
#: A built-in app whose agent is the app: its server is in the agent's own block,
#: beside a user's server and another app's, where a person-waited start would
#: otherwise leave it to the first turn.
_APP_AGENT = "pet"
_APP_SERVER = "pet:pet"
_APP_PARAMS = {
    "sessionId": _SID,
    "mcpServers": [{"name": _CORE}],
    "_meta": {
        "kiro": {
            "customAgents": [
                {
                    "id": _APP_AGENT,
                    "mcpServers": {_APP_SERVER: {}, "users-fast": {}, "other:srv": {}},
                },
            ]
        }
    },
}


def _install_app(name: str, agent: str = "") -> None:
    """An enabled installed app whose manifest declares *agent* (none when empty)."""
    from kiro_crew.apps import manager
    from kiro_crew.apps.manager import InstalledApp, _write_installed

    root = manager.app_dir(name)
    root.mkdir(parents=True)
    manifest: dict = {"name": name, "version": "1.0.0"}
    if agent:
        (root / "agents").mkdir()
        (root / "agents" / f"{agent}.json").write_text(json.dumps({"name": agent}), "utf-8")
        manifest["agents"] = [f"agents/{agent}.json"]
    (root / manager.APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), "utf-8")
    _write_installed(name, InstalledApp(name=name, version="1.0.0", enabled=True))


class TestAnAppAgentsOwnServer:
    def test_its_app_servers_are_named_by_the_owning_apps_prefix(self):
        from kiro_crew.acp.mcp_start_wait import own_app_servers

        assert own_app_servers(_APP_PARAMS, _APP_AGENT, "pet") == (_APP_SERVER,)

    def test_an_installed_apps_agent_keeps_its_declared_name(self):
        """The agent ``helper`` of app ``shop``: ownership comes from the app, not the name."""
        from kiro_crew.acp.mcp_start_wait import own_app_servers

        agents = [{"id": "helper", "mcpServers": {"shop:catalog": {}, "pet:pet": {}}}]
        params = {**_PARAMS, "_meta": {"kiro": {"customAgents": agents}}}

        assert own_app_servers(params, "helper", "shop") == ("shop:catalog",)
        # Another agent's block holds them: not this agent's.
        assert own_app_servers(params, "other", "shop") == ()

    def test_an_agent_no_app_declares_has_none(self):
        from kiro_crew.acp.mcp_start_wait import own_app_servers, owning_app_for_start

        assert own_app_servers(_APP_PARAMS, _APP_AGENT, "") == ()
        assert owning_app_for_start("") == ""

    def test_the_owner_comes_from_the_app_lookup(self, monkeypatch):
        from types import SimpleNamespace

        from kiro_crew.acp.mcp_start_wait import owning_app_for_start
        from kiro_crew.apps import manager

        monkeypatch.setattr(
            manager,
            "owning_app_for_agent",
            lambda agent, stop_after=None: (
                SimpleNamespace(app="shop") if agent == "helper" else None
            ),
        )

        assert owning_app_for_start("helper") == "shop"
        assert owning_app_for_start("worker") == ""

    def test_an_unreadable_owner_loses_only_the_longer_wait(self, monkeypatch):
        from kiro_crew.acp.mcp_start_wait import owning_app_for_start
        from kiro_crew.apps import manager

        def _boom(agent, stop_after=None):
            raise OSError("unreadable")

        monkeypatch.setattr(manager, "owning_app_for_agent", _boom)

        assert owning_app_for_start("helper") == ""

    @pytest.mark.asyncio
    async def test_a_person_waiting_still_waits_for_the_agents_own_app_server(
        self, runtime, monkeypatch
    ):
        monkeypatch.setattr(runtime_session_load, "APP_SERVER_WAIT_SECS", FALLBACK_TIMEOUT_SECS)
        monkeypatch.setattr(
            runtime_session_load, "owning_app_for_start", lambda agent, stop_after=None: "pet"
        )
        handle = _handle(_status(**{_CORE: "connected", _APP_SERVER: "connecting"}))
        task = asyncio.ensure_future(
            runtime._wait_managed_mcp(
                handle, _APP_PARAMS, _APP_AGENT, FALLBACK_TIMEOUT_SECS, 0, FOREGROUND
            )
        )
        try:
            await async_wait_until(lambda: _parked(handle))
            assert not task.done()
            _deliver(handle, _status(**{_CORE: "connected", _APP_SERVER: "connected"}))
            await finished(task, "foreground start")
        finally:
            task.cancel()
        assert _APP_SERVER not in handle._mcp_report.not_ready().get("connecting", ())

    @pytest.mark.asyncio
    async def test_an_app_server_that_never_answers_costs_its_cap_and_is_named_late(
        self, runtime, monkeypatch
    ):
        monkeypatch.setattr(runtime_session_load, "APP_SERVER_WAIT_SECS", 0)
        monkeypatch.setattr(
            runtime_session_load, "owning_app_for_start", lambda agent, stop_after=None: "pet"
        )
        handle = _handle(_status(**{_CORE: "connected", _APP_SERVER: "connecting"}))

        await finished(
            runtime._wait_managed_mcp(
                handle, _APP_PARAMS, _APP_AGENT, FALLBACK_TIMEOUT_SECS, 0, FOREGROUND
            ),
            "foreground start",
        )

        assert _APP_SERVER in handle._mcp_report.not_ready()["connecting"]

    @pytest.mark.asyncio
    async def test_the_owner_is_looked_up_by_the_agents_own_id_not_its_wire_alias(
        self, runtime, monkeypatch
    ):
        """A KAS alias (``plan-crewmate``) is not a name the app lookup knows."""
        asked: list[tuple[str, object]] = []
        monkeypatch.setattr(runtime_session_load, "APP_SERVER_WAIT_SECS", 0)
        monkeypatch.setattr(
            runtime_session_load,
            "owning_app_for_start",
            lambda agent, stop_after=None: asked.append((agent, stop_after)) or "",
        )
        agents = [{"id": "plan-crewmate", "mcpServers": {"planner:plan": {}}}]
        params = {**_APP_PARAMS, "_meta": {"kiro": {"customAgents": agents}}}
        handle = _handle(_status(**{_CORE: "connected"}))

        await finished(
            runtime._wait_managed_mcp(handle, params, "plan", FALLBACK_TIMEOUT_SECS, 0, FOREGROUND),
            "foreground start",
        )

        # The lookup is narrowed to the apps whose servers the alias's block sent.
        assert asked == [("plan", frozenset({"planner"}))]

    @pytest.mark.asyncio
    async def test_a_real_app_agents_start_waits_for_its_own_server(
        self, runtime, monkeypatch, tmp_path
    ):
        """No stub: the real owner walk finds the app and the start waits for its server."""
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
        from kiro_crew.apps import manager_lookup

        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
        _install_app("aaa-first")
        _install_app(_APP_AGENT, _APP_AGENT)
        _install_app("zzz-after", _APP_AGENT)
        read: list[str] = []
        real = manager_lookup._declared_agents
        monkeypatch.setattr(
            manager_lookup, "_declared_agents", lambda entry: read.append(entry.name) or real(entry)
        )
        monkeypatch.setattr(runtime_session_load, "APP_SERVER_WAIT_SECS", FALLBACK_TIMEOUT_SECS)
        handle = _handle(_status(**{_CORE: "connected", _APP_SERVER: "connecting"}))
        task = asyncio.ensure_future(
            runtime._wait_managed_mcp(
                handle, _APP_PARAMS, _APP_AGENT, FALLBACK_TIMEOUT_SECS, 0, FOREGROUND
            )
        )
        try:
            await async_wait_until(lambda: _parked(handle))
            assert not task.done()
            _deliver(handle, _status(**{_CORE: "connected", _APP_SERVER: "connected"}))
            await finished(task, "foreground start")
        finally:
            task.cancel()
        assert read == ["aaa-first", _APP_AGENT]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("where", ["block", "session"])
    async def test_a_start_ends_the_owner_walk_at_the_last_app_it_sent_servers_of(
        self, runtime, monkeypatch, tmp_path, where
    ):
        """An agent no sent app declares: the apps after ``pet`` are not read, off the loop."""
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
        import threading

        from kiro_crew.apps import manager_lookup

        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
        _install_app("aaa-first")
        _install_app(_APP_AGENT)
        # Owns the agent, but sorts after every app whose servers were sent: the
        # start could not wait for any server of it.
        _install_app("zzz-after", "helper")
        read: list[tuple[str, int]] = []
        real = manager_lookup._declared_agents

        def recording(entry):
            read.append((entry.name, threading.get_ident()))
            return real(entry)

        monkeypatch.setattr(manager_lookup, "_declared_agents", recording)
        if where == "block":
            agents = [{"id": "helper", "mcpServers": {_APP_SERVER: {}, "users-fast": {}}}]
            session = [{"name": _CORE}]
        else:
            agents = [{"id": "helper", "mcpServers": {"users-fast": {}}}]
            session = [{"name": _CORE}, {"name": _APP_SERVER}]
        params = {**_APP_PARAMS, "mcpServers": session, "_meta": {"kiro": {"customAgents": agents}}}
        handle = _handle(
            _status(**{_CORE: "connected", "users-fast": "connected", _APP_SERVER: "connected"})
        )

        await finished(
            runtime._wait_managed_mcp(
                handle, params, "helper", FALLBACK_TIMEOUT_SECS, 0, FOREGROUND
            ),
            "foreground start",
        )

        assert [name for name, _ in read] == ["aaa-first", _APP_AGENT]
        assert threading.get_ident() not in {thread for _, thread in read}

    @pytest.mark.asyncio
    async def test_the_wait_is_on_the_names_the_walk_was_ended_by(self, runtime, monkeypatch):
        """The sent names are read once: a change to the params during the lookup moves
        neither the walk's end nor the servers waited for."""
        waited: list[tuple[str, ...]] = []
        params = {
            **_APP_PARAMS,
            "mcpServers": [{"name": _CORE}, {"name": "shop:one"}],
            "_meta": {"kiro": {"customAgents": [{"id": "helper", "mcpServers": {}}]}},
        }

        def lookup(agent, stop_after=None):
            params["mcpServers"][1]["name"] = "shop:two"
            return "shop"

        async def wait(handle, names, cap):
            waited.append(tuple(names))

        monkeypatch.setattr(runtime_session_load, "owning_app_for_start", lookup)
        monkeypatch.setattr(runtime_session_load, "wait_own_app_servers", wait)
        handle = _handle(
            _status(**{_CORE: "connected", "shop:one": "connected", "shop:two": "connected"})
        )

        await finished(
            runtime._wait_managed_mcp(
                handle, params, "helper", FALLBACK_TIMEOUT_SECS, 0, FOREGROUND
            ),
            "foreground start",
        )

        assert waited == [("shop:one",)]

    @pytest.mark.asyncio
    async def test_a_start_that_sent_no_app_server_does_not_look_up_the_owner(
        self, runtime, monkeypatch
    ):
        asked: list[str] = []
        monkeypatch.setattr(
            runtime_session_load,
            "owning_app_for_start",
            lambda agent, stop_after=None: asked.append(agent) or "",
        )
        handle = _handle(_status(**_ALL_UP))

        await finished(_start(runtime, handle, FOREGROUND), "foreground start")

        assert asked == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("how", ["host-disabled", "registry-dropped"])
    async def test_a_settled_app_server_is_not_waited_for(self, runtime, monkeypatch, how):
        """A server the host says will never start ends the wait at once, not at the cap."""
        monkeypatch.setattr(runtime_session_load, "APP_SERVER_WAIT_SECS", FALLBACK_TIMEOUT_SECS)
        monkeypatch.setattr(
            runtime_session_load, "owning_app_for_start", lambda agent, stop_after=None: "pet"
        )
        frame = _status(**{_CORE: "connected"})
        if how == "registry-dropped":
            frame.params["accessModeFilteredServers"] = [{"name": _APP_SERVER}]
        else:
            frame.params["servers"].append({"name": _APP_SERVER, "status": "disabled"})
        handle = _handle(frame)
        task = asyncio.ensure_future(
            runtime._wait_managed_mcp(
                handle, _APP_PARAMS, _APP_AGENT, FALLBACK_TIMEOUT_SECS, 0, FOREGROUND
            )
        )
        try:
            # It must return before anything else arrives: a parked wait here is the bug.
            await finished(
                task,
                "foreground start with a settled app server",
                timeout=DEFAULT_PROGRESS_WINDOW_SECS,
            )
        finally:
            task.cancel()

    @pytest.mark.asyncio
    async def test_a_waited_app_server_is_not_left_to_the_first_turn_hold(
        self, runtime, monkeypatch
    ):
        """Its own 10 s bound is the whole wait: the first turn does not hold for it again."""
        monkeypatch.setattr(runtime_session_load, "APP_SERVER_WAIT_SECS", 0)
        monkeypatch.setattr(
            runtime_session_load, "owning_app_for_start", lambda agent, stop_after=None: "pet"
        )
        handle = _handle(_status(**{_CORE: "connected", _APP_SERVER: "connecting"}))

        await finished(
            runtime._wait_managed_mcp(
                handle, _APP_PARAMS, _APP_AGENT, FALLBACK_TIMEOUT_SECS, 0, FOREGROUND
            ),
            "foreground start",
        )

        left = handle.mcp_session_report().left_to_turn
        assert _APP_SERVER not in left
        assert "users-fast" in left


def test_a_conductors_start_requires_its_work_and_dashboard_servers() -> None:
    """In a 1000-worker run a fresh conductor's first turn ran before
    ``kirocrew-work`` connected and dispatched 0 of its first 100 items. Every
    Crew server a conductor's spec mounts is required at its start, HTTP-served
    or not (``http_control_plane_deferred`` is gone), so its first turn has them."""
    from kiro_crew.acp.mcp_session_report import required_managed_servers

    servers = [
        {"type": "http", "name": n, "url": f"http://127.0.0.1:40123/mcp/{n}"}
        for n in ("kirocrew-core", "kirocrew-work", "kirocrew-dashboard")
    ]
    params = {"sessionId": "s", "mcpServers": servers}
    required = required_managed_servers(params, "kirocrew-conductor")
    assert {"kirocrew-core", "kirocrew-work", "kirocrew-dashboard"} <= set(required)


@pytest.mark.asyncio
@pytest.mark.parametrize("tools", [[], ["@web"]])
async def test_a_tool_free_one_liner_waits_for_no_report(runtime, monkeypatch, tools):
    """On an engine chats share, a chat title waited the whole six-second ceiling."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    handle = _handle()
    params: dict[str, Any] = {"mcpServers": []}
    attach_kas_custom_agents(params, [{"id": "kirocrew-lite", "prompt": "p", "tools": tools}])
    ceilings: list[float | None] = []

    async def drain_init(**kwargs: Any) -> None:
        ceilings.append(kwargs["no_report_ceiling"])

    monkeypatch.setattr(handle, "drain_init", drain_init)
    await runtime._wait_managed_mcp(handle, params, "kirocrew-lite", 1.0, 0)
    assert ceilings == [None if tools else 0.0]
