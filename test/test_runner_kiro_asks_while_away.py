"""A Kiro or DeepSeek chat on a runner is asked for permission while the person's computer is off.

Its own Kiro Crew on the runner answers as that computer would have, or the ask waits.
What the computer says of the agent, and how the runtime there reads a turn it did not
start. The session host between them: ``test_kirocrew_server_attached_runtime.py``.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any, AsyncIterator
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio

from kiro_crew.acp.harness.kas import KasHarness
from kiro_crew.acp.kas_permissions import CREW_ONLY_ENTRY_KEYS
from kiro_crew.acp.remote_engine import joined_rules, joins_by_ask, joins_turns
from kiro_crew.acp.runtime import AcpRuntime, AcpSessionHandle
from kiro_crew.acp.session_handle_agent_turns import JoinedTurnsQueue, frame_queue_for
from kiro_crew.acp.types import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_DEEPSEEK,
    ACP_BACKEND_KAS,
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    METHOD_REQUEST_PERMISSION,
    METHOD_SESSION_UPDATE,
)
from kiro_crew.agent_sdk import joined_session_rules, live_pre_tool_matchers
from kiro_crew.connected_servers import runner_crew
from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.connected_servers.runner_session import PreparedRunnerSession, RunnerSessionRelay
from kiro_crew.dashboard import runner_chat_rules
from kiro_crew.platform import governance, governance_profiles
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import async_wait_until, await_until

SID = "sess-joined"
KEY = "dashboard:chat-1"


# -- the runtime on the runner --------------------------------------------------------------
class _Joined:
    """A handle on a conversation another client prompts, fed as its engine speaks."""

    def __init__(self) -> None:
        rt = AcpRuntime(work_dir="/tmp")
        rt._acp_backend = ACP_BACKEND_KAS
        self.reader = asyncio.StreamReader()
        proc = MagicMock()
        proc.stdout = self.reader
        proc.stdin.drain = AsyncMock()
        proc.returncode = None
        proc.pid = rt._pid = UNALLOCATABLE_PID
        rt._process = proc
        rt._initialized = True
        self.written = proc.stdin.write
        self.turns = 0
        queue = frame_queue_for(False, False, True)
        rt._session_queues[SID] = queue
        self.handle = AcpSessionHandle(SID, queue, rt)
        assert self.handle.watch_agent_turns(self._turn) is True
        self.task = asyncio.ensure_future(rt._reader_loop())

    def _turn(self) -> None:
        self.turns += 1

    def feed(self, msg: dict[str, Any]) -> None:
        self.reader.feed_data((json.dumps(msg) + "\n").encode())

    def update(self, **update: Any) -> None:
        params = {"sessionId": SID, "update": update}
        self.feed({"method": METHOD_SESSION_UPDATE, "params": params})

    def boundary(self, kind: str, **fields: Any) -> None:
        self.update(sessionUpdate="session_info_update", _meta={"kiro": {"kind": kind, **fields}})

    def call(self, call: str, command: str) -> None:
        self.update(
            sessionUpdate="tool_call",
            toolCallId=call,
            title=command,
            kind="execute",
            status="pending",
            rawInput={"command": command},
        )

    def ask(self, n: int, call: str) -> None:
        options = [
            {"optionId": "yes", "kind": "allow_once", "name": "Allow"},
            {"optionId": "no", "kind": "reject_once", "name": "Deny"},
        ]
        params = {"sessionId": SID, "toolCall": {"toolCallId": call}, "options": options}
        self.feed({"id": n, "method": METHOD_REQUEST_PERMISSION, "params": params})

    def answers(self) -> dict[int, str]:
        sent = [json.loads(c.args[0]) for c in self.written.call_args_list]
        return {
            m["id"]: m["result"]["outcome"].get("optionId")
            for m in sent
            if "method" not in m and "outcome" in (m.get("result") or {})
        }


@pytest_asyncio.fixture
async def joined() -> AsyncIterator[_Joined]:
    made = _Joined()
    yield made
    made.task.cancel()
    await asyncio.gather(made.task, return_exceptions=True)


async def _next_ask(stream: Any) -> Any:
    async def read() -> Any:
        async for event in stream:
            if event.kind in (EVENT_PERMISSION_REQUEST, EVENT_COMPLETE):
                return event
        raise AssertionError("the turn ended with neither")

    return await await_until(asyncio.ensure_future(read()), what="an ask or the end")


def test_a_joined_deepseek_session_reads_turns_other_clients_start() -> None:
    engine = SimpleNamespace(joins=True)

    def reads(backend: str, engine: Any) -> bool:
        return joins_by_ask(SimpleNamespace(acp_backend=backend, _remote_engine=engine))

    assert reads(ACP_BACKEND_DEEPSEEK, engine) and reads(ACP_BACKEND_KAS, engine)
    # Claude Code's own queue opens on anything it says between prompts.
    assert not reads(ACP_BACKEND_CLAUDE, engine)
    assert not reads(ACP_BACKEND_DEEPSEEK, None)
    assert isinstance(frame_queue_for(True, False, True), JoinedTurnsQueue)
    assert not isinstance(frame_queue_for(True, False, False), JoinedTurnsQueue)


def test_a_chat_watches_the_turns_of_a_conversation_it_joined() -> None:
    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.providers.acp_turns import watch_agent_turns

    client = MagicMock(spec=AcpSessionProvider)
    client.backend, client._handle = ACP_BACKEND_DEEPSEEK, MagicMock()
    client.watch_agent_turns.return_value = True
    runtime = client._handle._runtime = SimpleNamespace(acp_backend=ACP_BACKEND_DEEPSEEK)
    provider: Any = SimpleNamespace(_client=client)
    assert watch_agent_turns(provider, lambda: None) is False
    runtime._remote_engine = SimpleNamespace(joins=True)
    assert watch_agent_turns(provider, lambda: None) is True


def test_only_a_joined_session_reads_turns_other_clients_start() -> None:
    assert isinstance(frame_queue_for(False, True, True), JoinedTurnsQueue)
    assert not isinstance(frame_queue_for(False, True), JoinedTurnsQueue)


@pytest.mark.asyncio
async def test_the_answer_to_a_refusals_steer_does_not_end_the_turn(joined: _Joined) -> None:
    joined.boundary("turn_start", userMessageTag="t")
    joined.call("c-1", "rm -rf build")
    joined.ask(1, "c-1")
    await async_wait_until(lambda: joined.turns == 1)
    stream = joined.handle.stream_unsolicited()
    first = await _next_ask(stream)
    assert first.is_shell and first.raw_params_trusted
    # What the engine answers to a request nobody waits on any more.
    joined.feed({"id": 41, "result": {}})
    joined.call("c-2", "rm four")
    joined.ask(2, "c-2")
    second = await _next_ask(stream)
    # The same turn, so the second call is still known for what it is.
    assert second.kind == EVENT_PERMISSION_REQUEST
    assert second.is_shell and second.raw_tool_params == {"command": "rm four"}
    joined.boundary("turn_end", stopReason="end_turn")
    assert (await _next_ask(stream)).kind == EVENT_COMPLETE
    assert joined.turns == 1


@pytest.mark.asyncio
async def test_a_reader_that_comes_back_mid_turn_reads_the_call_before_its_ask(
    joined: _Joined,
) -> None:
    joined.call("c-1", "rm four")
    joined.ask(1, "c-1")
    await async_wait_until(lambda: joined.turns == 1)
    stream = joined.handle.stream_unsolicited()
    ask = await _next_ask(stream)
    assert ask.is_shell and ask.raw_tool_params == {"command": "rm four"}
    # The engine's end of a turn whose start this reader never saw still ends it.
    joined.boundary("turn_end", stopReason="end_turn")
    assert (await _next_ask(stream)).kind == EVENT_COMPLETE


@pytest.mark.asyncio
async def test_an_ask_for_a_call_it_never_read_is_refused(joined: _Joined) -> None:
    joined.ask(7, "c-gone")
    joined.boundary("turn_end", stopReason="end_turn")
    await async_wait_until(lambda: joined.turns == 1)
    # No consumer sees it: nothing tells what the call is.
    assert (await _next_ask(joined.handle.stream_unsolicited())).kind == EVENT_COMPLETE
    assert joined.answers() == {7: "no"}


# -- the agent's rules, from the computer to the runner --------------------------------------
_ENTRY = {
    "id": "held",
    "prompt": "secret words",
    "mcpServers": {"x": {"env": {"KEY": "v"}}},
    "permissions": [{"rule": 1}],
    **{key: ["kept"] for key in CREW_ONLY_ENTRY_KEYS},
}


def test_the_computer_says_the_rules_and_not_the_prompt_or_the_servers() -> None:
    provider = SimpleNamespace(kas_registered_agents=[_ENTRY], kas_projected_agent="held")
    said = joined_session_rules.agent_rules(provider)
    assert said is not None and said["agent"] == "held"
    [entry] = said["agents"]
    assert entry["permissions"] == [{"rule": 1}]
    assert "prompt" not in entry and "mcpServers" not in entry
    provider.kas_projected_agent = "the-engines-own"
    assert joined_session_rules.agent_rules(provider) is None
    assert joined_session_rules.agent_rules(SimpleNamespace()) is None


def test_a_deepseek_chat_says_rules_unless_its_agent_file_bans_tools() -> None:
    runtime = SimpleNamespace(acp_backend=ACP_BACKEND_DEEPSEEK)
    handle = SimpleNamespace(_runtime=runtime, spec_zero_tools=False, spec_denied_tools=frozenset())
    provider = SimpleNamespace(_client=SimpleNamespace(_handle=handle))
    said = {"agent": "held", "agents": []}
    assert joined_session_rules.agent_rules(provider, "held") == said
    handle.spec_denied_tools = frozenset({("notes", "write")})
    assert joined_session_rules.agent_rules(provider, "held") is None
    handle.spec_denied_tools, handle.spec_zero_tools = frozenset(), True
    assert joined_session_rules.agent_rules(provider, "held") is None


def test_the_joined_session_decides_by_the_rules_it_was_told() -> None:
    from kiro_crew.acp.kas_permissions import CREW_SHELL_ALLOWLIST_KEY

    engine = SimpleNamespace(joins=True, rules=None)
    runtime = SimpleNamespace(_remote_engine=engine, _harness=KasHarness())
    handle = SimpleNamespace(_runtime=runtime)
    provider = SimpleNamespace(_client=SimpleNamespace(_handle=handle))
    joined_session_rules.follow_rules(provider)
    assert not hasattr(handle, "kas_spec_shell_allowlist")  # told nothing
    entry = {"id": "held", CREW_SHELL_ALLOWLIST_KEY: ["touch .*"]}
    engine.rules = {"agent": "held", "agents": [entry]}
    joined_session_rules.follow_rules(provider)
    assert handle.kas_spec_shell_allowlist == ("touch .*",)
    assert joins_turns(runtime) and joined_rules(runtime) == engine.rules
    engine.joins = False
    assert joined_rules(runtime) is None


@pytest.fixture
def nothing_kept_here(monkeypatch: pytest.MonkeyPatch) -> Any:
    """A computer with no rule of its own that the runner would miss."""
    monkeypatch.setattr(governance, "_operator_tool_lists", lambda: ((), ()))
    monkeypatch.setattr(governance_profiles, "resolve_task_bound_profile", lambda _a: None)
    monkeypatch.setattr(live_pre_tool_matchers, "live_pre_tool_matchers", lambda *_a, **_k: ())
    return monkeypatch


def _chat(**slot: Any) -> tuple[Any, Any]:
    provider = SimpleNamespace(kas_registered_agents=[{"id": "held"}], kas_projected_agent="held")
    return SimpleNamespace(key="chat-1", agent="held", **slot), provider


@pytest.mark.asyncio
async def test_a_chat_the_runner_can_decide_for_says_its_rules(nothing_kept_here: Any) -> None:
    slot, provider = _chat()
    said = await runner_chat_rules.chat_rules(slot, provider, KEY)
    assert said == {"agent": "held", "agents": [{"id": "held"}]}
    nothing_kept_here.setattr(runner_chat_rules, "MAX_RULES_BYTES", 5)
    assert await runner_chat_rules.chat_rules(slot, provider, KEY) is None


def _always_asks(patch: pytest.MonkeyPatch) -> None:
    patch.setattr(governance, "_operator_tool_lists", lambda: (("bash",), ()))


def _unread_lists(patch: pytest.MonkeyPatch) -> None:
    patch.setattr(governance, "_operator_tool_lists", lambda: ((), None))


def _bound_profile(patch: pytest.MonkeyPatch) -> None:
    patch.setattr(governance_profiles, "resolve_task_bound_profile", lambda _a: object())


def _a_hook(patch: pytest.MonkeyPatch) -> None:
    patch.setattr(live_pre_tool_matchers, "live_pre_tool_matchers", lambda *_a, **_k: ("*",))


def _an_unreadable_hook(patch: pytest.MonkeyPatch) -> None:
    unread = MagicMock(side_effect=OSError)
    patch.setattr(live_pre_tool_matchers, "live_pre_tool_matchers", unread)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kept", [_always_asks, _unread_lists, _bound_profile, _a_hook, _an_unreadable_hook]
)
async def test_a_rule_only_the_computer_can_apply_leaves_the_ask_waiting(
    nothing_kept_here: Any, kept: Any
) -> None:
    kept(nothing_kept_here)
    assert await runner_chat_rules.chat_rules(*_chat(), KEY) is None


@pytest.mark.asyncio
async def test_an_apps_chat_leaves_its_asks_waiting(nothing_kept_here: Any) -> None:
    assert await runner_chat_rules.chat_rules(*_chat(_app="notes"), KEY) is None


def _relay(harness: str, monkeypatch: pytest.MonkeyPatch) -> RunnerSessionRelay:
    monkeypatch.setattr(runner_crew, "about", lambda _k: {"title": "Plan"})
    prepared = PreparedRunnerSession(
        server_id="srv",
        server_name="Team server",
        url="https://server.example",
        lease_id="lease",
        session_key=KEY,
        pool_name="Static runners",
    )
    relay = RunnerSessionRelay(prepared, harness)
    relay.policy = {}
    return relay


@pytest.mark.parametrize("harness", ["kas", "deepseek"])
def test_only_a_ruled_chats_prompt_says_rules(
    harness: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    kiro, claude = (_relay(h, monkeypatch) for h in (harness, "claude"))
    kiro._rules = {"agent": "a", "agents": []}
    said = kiro._about("session/prompt")
    assert said == {"title": "Plan", contract.CREW_RULES: kiro._rules}
    kiro._rules = None
    # Said as None: it takes back the rules an earlier message sent.
    assert kiro._about("session/prompt") == {"title": "Plan", contract.CREW_RULES: None}
    for quiet in (kiro._about("session/new"), claude._about("session/prompt")):
        assert quiet is not None and contract.CREW_RULES not in quiet


@pytest.mark.asyncio
async def test_rules_that_cannot_be_read_are_said_as_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner_crew, "_rules", AsyncMock(side_effect=OSError))
    assert await runner_crew.agent_rules(KEY) is None
    monkeypatch.setattr(runner_crew, "_rules", None)
    assert await runner_crew.agent_rules(KEY) is None
