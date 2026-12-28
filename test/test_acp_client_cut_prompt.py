"""A prompt without an answer stays out of the next turn on the shared background session.

On a harness with one process per session, every one-liner (a chat's title, a summary),
every background turn (a channel's title) and a failed task's lesson run on one shared
conversation, and ``session/update`` frames carry no request id. So an agent that still works on a prompt
nobody waits for opens the next answer with that prompt's text, and Claude Code hands
both prompts to the model in one message. The client here reads a real
``asyncio.StreamReader``.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.acp import client as acp_client
from kiro_crew.acp.client import AcpClient, AcpError, AcpTimeoutError
from kiro_crew.acp.disposed_session import DISPOSED_SESSION_DETAILS
from kiro_crew.acp.liveness import VERDICT_DEAD
from kiro_crew.acp.types import EVENT_TEXT_CHUNK
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_STRANDS,
)
from kiro_crew.llm_helpers import background_turn, run_bg_oneliner
from kiro_crew.providers import acp_lifecycle
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.session_background import _ProviderBgSession
from kiro_crew.taskrunner_parts import run_reporting
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, finished

#: These tests start background helper turns, which are skipped while the host's
#: memory posture is critical (see ``ample_host_free_memory``).
pytestmark = pytest.mark.usefixtures("ample_host_free_memory")


class _Agent:
    """Answers each prompt at once, except the first, which stays open.

    As a real agent does, it ends the open prompt before it starts the next one, and
    what that prompt had left to say comes first.
    """

    def __init__(self, *, holds_first: bool = True) -> None:
        self.stdout = asyncio.StreamReader()
        self.wire: list[str] = []
        self._holds_next = holds_first
        self._open: int | None = None

    def process(self) -> MagicMock:
        proc = MagicMock(returncode=None, stdout=self.stdout)
        proc.stdin.write = self._write
        proc.stdin.drain = AsyncMock()
        return proc

    def _send(self, frame: dict) -> None:
        self.stdout.feed_data((json.dumps({"jsonrpc": "2.0", **frame}) + "\n").encode())

    def say(self, text: str) -> None:
        update = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}
        self._send({"method": "session/update", "params": {"sessionId": "s1", "update": update}})

    def end_open(self) -> None:
        if self._open is not None:
            self.say("Late title")
            self._send({"id": self._open, "result": {"stopReason": "end_turn"}})
            self._open = None

    def fail_open(self, code: int = -32000, details: str = "") -> None:
        error = {"code": code, "message": "refused", "data": {"details": details}}
        self._send({"id": self._open, "error": error})
        self._open = None

    def new_conversation(self) -> None:
        self.wire.append("new conversation")
        self._open = None

    def _write(self, data: bytes) -> None:
        for frame in map(json.loads, data.splitlines()):
            text = frame["params"]["prompt"][0]["text"]
            self.wire.append(text)
            if self._holds_next:
                self._holds_next, self._open = False, frame["id"]
                continue
            self.end_open()
            self.say(f"Title for {text}")
            self._send({"id": frame["id"], "result": {"stopReason": "end_turn"}})


class _Provider(AcpProvider):
    """The shared session's provider: its own client on *agent*, with a warm reset."""

    def __init__(self, agent: _Agent, backend: str = ACP_BACKEND_CLAUDE) -> None:
        self._agent = agent
        client = self._client = AcpClient(acp_backend=backend)
        client._process, client._session_id = agent.process(), "s1"
        client.ensure_ready = AsyncMock()  # type: ignore[method-assign]

    def stream(self, message, **kwargs):
        return self._client.stream_events(message, **kwargs)

    async def start(self) -> None:
        await self._client.ensure_ready()

    async def new_conversation(self) -> None:
        self._agent.new_conversation()
        self._client.prompt_unanswered = False


def _sessions(provider: _Provider) -> SimpleNamespace:
    entry = SimpleNamespace(provider=provider, semaphore=asyncio.BoundedSemaphore(1))

    async def recycle_background(**_kw) -> None:
        # As the real one: it takes the permit a turn takes.
        async with entry.semaphore:
            pass

    async def get_or_create(_key: str, **_kw) -> tuple:
        await entry.semaphore.acquire()
        return provider, False, False

    return SimpleNamespace(
        get_bg_session=AsyncMock(side_effect=lambda **_kw: _ProviderBgSession(entry)),
        get_or_create=get_or_create,
        release=lambda _key: entry.semaphore.release(),
        recycle_background=recycle_background,
    )


async def _one_liner(sessions: SimpleNamespace, text: str, **kwargs) -> str:
    return await run_bg_oneliner(sessions, text, memory_gate=False, **kwargs)


async def _background_turn(sessions: SimpleNamespace, text: str, **kwargs) -> str:
    async with background_turn(sessions, task="channel_title", fresh_conversation=True) as client:
        events = client.stream(text, **kwargs)
        return "".join([e.text async for e in events if e.kind == EVENT_TEXT_CHUNK])


async def _task_lesson(sessions: SimpleNamespace, text: str) -> None:
    runner = SimpleNamespace(_sessions=sessions, _ctx=None)
    await run_reporting._call_llm_for_lesson(runner, text)


async def _on_the_wire(agent: _Agent, title) -> asyncio.Task:
    reading = asyncio.ensure_future(title)
    await async_wait_until(lambda: agent.wire == ["chat one"])
    return reading


async def _cut(reading: asyncio.Task) -> None:
    """End *reading* the way its caller's timeout does."""
    reading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await finished(reading, "the cut title")


async def _outlives_its_caller(agent: _Agent, provider: _Provider) -> None:
    await _cut(await _on_the_wire(agent, _one_liner(_sessions(provider), "chat one")))


async def _outlives_the_read(agent: _Agent, provider: _Provider) -> None:
    with pytest.raises(AcpTimeoutError):
        await finished(_background_turn(_sessions(provider), "chat one", timeout=0.0), "the read")


async def _goes_over_its_budget(agent: _Agent, provider: _Provider) -> None:
    title = _one_liner(_sessions(provider), "chat one", max_output_bytes=4)
    reading = await _on_the_wire(agent, title)
    agent.say("far too long")
    with pytest.raises(ValueError, match="output budget"):
        await finished(reading, "the title over its budget")


async def _is_refused(agent: _Agent, provider: _Provider) -> None:
    reading = await _on_the_wire(agent, _one_liner(_sessions(provider), "chat one"))
    agent.fail_open()
    with pytest.raises(AcpError, match="refused"):
        await finished(reading, "the refused title")


async def _loses_its_worker(agent: _Agent, provider: _Provider) -> None:
    """The client keeps the session id, for a chat whose next turn loads it again."""
    reading = await _on_the_wire(agent, _one_liner(_sessions(provider), "chat one"))
    agent.fail_open(-32603, DISPOSED_SESSION_DETAILS[ACP_BACKEND_STRANDS][0])
    with pytest.raises(AcpError, match="stopped working on this chat"):
        await finished(reading, "the title whose worker is gone")
    assert provider._client._resume_session_id == "s1"


async def _is_cut_while_it_is_written(agent: _Agent, provider: _Provider) -> None:
    """The agent has all of it before the write's drain ends."""
    stdin = provider._client._process.stdin
    with pytest.MonkeyPatch.context() as full_pipe:
        full_pipe.setattr(stdin, "drain", asyncio.Event().wait)
        await _outlives_its_caller(agent, provider)


async def _falls_silent(agent: _Agent, provider: _Provider) -> None:
    """The client ends the turn for its reader, with the text it has."""
    provider._client._consult_liveness_model_wait = AsyncMock(  # type: ignore[method-assign]
        return_value=(VERDICT_DEAD, "no activity")
    )
    with pytest.MonkeyPatch.context() as impatient:
        impatient.setattr(acp_client, "_READ_TIMEOUT", 0.01)
        impatient.setattr(acp_client, "_STALE_TURN_TIMEOUT", 0.0)
        reading = await _on_the_wire(agent, _one_liner(_sessions(provider), "chat one"))
        agent.say("Half a title")
        assert await finished(reading, "the silent title") == "Half a title"


@pytest.mark.parametrize(
    "first_title",
    [
        _outlives_its_caller,
        _outlives_the_read,
        _goes_over_its_budget,
        _is_refused,
        _is_cut_while_it_is_written,
        _falls_silent,
    ],
)
@pytest.mark.asyncio
async def test_a_title_without_an_answer_stays_out_of_the_next_ones(first_title):
    agent = _Agent()
    provider = _Provider(agent)
    await first_title(agent, provider)

    for text in ("chat two", "chat three"):
        title = await finished(_one_liner(_sessions(provider), text), "the next title")
        assert title == f"Title for {text}"
    assert agent.wire == ["chat one", "new conversation", "chat two", "chat three"]


def _answers(agent: _Agent, _client: AcpClient) -> None:
    agent.end_open()


def _refuses(agent: _Agent, _client: AcpClient) -> None:
    agent.fail_open()


def _dies(_agent: _Agent, client: AcpClient) -> None:
    client._process.returncode = 1  # type: ignore[union-attr]


def _drops_the_tools(_agent: _Agent, client: AcpClient) -> None:
    client._emit_tool_interrupted_sel("test")


@pytest.mark.parametrize("ends", [_answers, _refuses, _dies, _drops_the_tools])
@pytest.mark.parametrize(
    "given_up",
    [_outlives_its_caller, _outlives_the_read, _is_cut_while_it_is_written, _falls_silent],
)
@pytest.mark.asyncio
async def test_a_prompt_given_up_is_owed_until_the_agent_ends_it(given_up, ends):
    """No turn is followed any more, and the agent still works on the prompt."""
    agent = _Agent()
    provider = _Provider(agent)
    client = provider._client
    assert client.prompt_owed() is False
    await given_up(agent, provider)
    assert (client.has_active_turn(), client.prompt_owed()) == (False, True)

    ends(agent, client)
    while ends in (_answers, _refuses) and client.prompt_owed():
        await finished(client._read_message(), "the late answer")
    assert client.prompt_owed() is False


@pytest.mark.asyncio
async def test_a_prompt_that_was_refused_is_not_owed():
    agent = _Agent()
    provider = _Provider(agent)
    await _is_refused(agent, provider)
    assert (provider.prompt_unanswered, provider._client.prompt_owed()) == (True, False)


@pytest.mark.parametrize("after", [_one_liner, _background_turn, _task_lesson])
@pytest.mark.parametrize("cut", [_one_liner, _background_turn, _task_lesson])
@pytest.mark.asyncio
async def test_each_turn_on_the_shared_session_leaves_a_prompt_without_an_answer(cut, after):
    agent = _Agent()
    sessions = _sessions(_Provider(agent))
    await _cut(await _on_the_wire(agent, cut(sessions, "chat one")))

    await finished(after(sessions, "chat two"), "the next turn")
    assert agent.wire == ["chat one", "new conversation", "chat two"]


@pytest.fixture
def shortest_way_to_the_wire(monkeypatch):
    """The next prompt reads no config on the way, so no other task gets a turn on it."""

    async def at_once(_timeout: float | None) -> float:
        return FALLBACK_TIMEOUT_SECS

    monkeypatch.setattr(acp_client, "_effective_prompt_timeout_async", at_once)


@pytest.mark.usefixtures("shortest_way_to_the_wire")
@pytest.mark.parametrize("answered", [True, False])
@pytest.mark.asyncio
async def test_a_title_that_waits_for_the_shared_session_gets_its_own_answer(answered):
    """It takes the permit the moment the first one gives it up, before that one tidied up."""
    agent = _Agent()
    sessions = _sessions(_Provider(agent))
    first = await _on_the_wire(agent, _one_liner(sessions, "chat one"))
    second = asyncio.ensure_future(_one_liner(sessions, "chat two"))
    await async_wait_until(lambda: sessions.get_bg_session.await_count == 2)
    if answered:
        agent.end_open()
    else:
        await _cut(first)

    assert await finished(second, "the second title") == "Title for chat two"
    if answered:
        assert await finished(first, "the first title") == "Late title"
    assert agent.wire == ["chat one", *([] if answered else ["new conversation"]), "chat two"]


@pytest.mark.asyncio
async def test_a_one_liner_cut_before_its_prompt_is_written_keeps_the_conversation(monkeypatch):
    agent = _Agent(holds_first=False)
    sessions = _sessions(_Provider(agent))
    preparing = asyncio.Event()

    async def slow_config(_timeout: float | None) -> float:
        preparing.set()
        return await asyncio.Event().wait()

    with monkeypatch.context() as slow:
        slow.setattr(acp_client, "_effective_prompt_timeout_async", slow_config)
        first = asyncio.ensure_future(_one_liner(sessions, "chat one"))
        await finished(preparing.wait(), "the prompt's preparation")
        await _cut(first)

    assert await finished(_one_liner(sessions, "chat two"), "the next title") == (
        "Title for chat two"
    )
    assert agent.wire == ["chat two"]


@pytest.mark.parametrize(
    ("backend", "first_title", "refusal"),
    [
        (ACP_BACKEND_OPENCODE, _outlives_its_caller, NotImplementedError("no reset")),
        (ACP_BACKEND_OPENCODE, _outlives_its_caller, AcpError("no idle session to replace")),
        (ACP_BACKEND_STRANDS, _loses_its_worker, NotImplementedError("no reset")),
        (ACP_BACKEND_GOOSE, _outlives_its_caller, NotImplementedError("no reset")),
    ],
    ids=["no reset", "failed reset", "lost worker", "record kept by the harness"],
)
@pytest.mark.asyncio
async def test_a_backend_that_cannot_reset_gets_a_new_process(
    backend, first_title, refusal, monkeypatch
):
    """The next one starts once the first has ended, on a new conversation, and the old one's
    record is deleted. goose itself deletes it, so it is asked while it still runs."""
    agent, successor = _Agent(), _Agent(holds_first=False)
    provider = _Provider(agent, backend)
    client = provider._client
    provider.new_conversation = AsyncMock(side_effect=refusal)  # type: ignore[method-assign]
    await first_title(agent, provider)
    steps: list[str] = []

    async def kill(**_kw) -> None:
        steps.append("ended")
        client._process.returncode = -9

    async def spawn() -> None:
        steps.append("started")
        client._process = successor.process()

    async def initialize() -> None:
        # As the real one: it loads the id kept for it, else it opens a new session.
        client._session_id = client._resume_session_id or "s2"

    async def ask_to_delete(_client: AcpClient, session_id: str) -> None:
        steps.append(f"asked to delete {session_id}")

    async def delete_record(session_id: str) -> None:
        steps.append(f"record of {session_id or 'no session'} deleted")

    del client.ensure_ready
    client._work_dir_ready = True
    provider.cleanup_session = delete_record  # type: ignore[method-assign]
    monkeypatch.setattr(acp_lifecycle, "_delete_harness_session", ask_to_delete)
    monkeypatch.setattr(client, "_kill_process_ending_leftovers", kill)
    monkeypatch.setattr(client, "_spawn", spawn)
    monkeypatch.setattr(client, "_initialize_session", initialize)
    monkeypatch.setattr(client, "_snapshot_process_tree", AsyncMock())

    for text in ("chat two", "chat three"):
        title = await finished(_one_liner(_sessions(provider), text), "the next title")
        assert title == f"Title for {text}"
    asked = ["asked to delete s1"] if backend == ACP_BACKEND_GOOSE else []
    assert steps == [*asked, "ended", "started", "record of s1 deleted"]
    assert client._session_id == "s2"
    assert (agent.wire, successor.wire) == (["chat one"], ["chat two", "chat three"])
