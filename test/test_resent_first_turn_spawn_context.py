"""A chat's first prompt that failed before any output, sent again.

KAS stores a prompt before it asks the model, and the turn's retry rewinds the
failed prompt before sending it again (``_discard_unanswered_attempt``), so the
model reads one copy. On a fresh session that copy was the only one carrying the
agentSpawn hooks' output: only the session's first turn runs them. Driven through a
real ``_run_chat`` on a real ``SessionManager`` record, with a backend whose
``history`` stores each attempt and drops a rewound one, as KAS does: the re-send
carries the kept output once, the hooks run once, and the model reads it once.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_runner_coverage_helpers import _complete, _quiet_sel, _runner_state, _slot

from kiro_crew.acp.types import EVENT_TEXT_CHUNK
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.dashboard import chat_runner
from kiro_crew.hooks import HOOK_EVENT_AGENT_SPAWN
from kiro_crew.providers.base import LLMEvent

_SPAWN = "SPAWN-CONTEXT"
_SPAWN_BLOCK = f"[Hook context]\n{_SPAWN}\n[End hook context]"

# The engine's answer to a throttled prompt, as KAS words it.
_THROTTLE = {
    "code": -32603,
    "message": "Prompt failed",
    "data": {
        "message": "Too many requests, please wait before trying again.",
        "errorType": "ClientThrottleError",
        "retryErrorType": "THROTTLING",
    },
}
_FIVE_XX = {"code": -32603, "message": "Internal error: API Error: Internal server error"}

#: The session manager's members a turn reads and writes the session's debts through.
_SESSION_DEBTS = (
    "get_or_create",
    "get_provider",
    "release",
    "provider_switch_replay_pending",
    "mark_provider_switch_replay",
    "provider_switch_replay_delivered",
    "note_provider_switch_replay_delivered",
    "commit_provider_switch_replay_sid",
    "mark_needs_reinjection",
    "consume_needs_reinjection",
    "first_turn_history_owed_pending",
    "mark_first_turn_history_owed",
    "consume_first_turn_history_owed",
    "remember_agent_spawn_context",
    "agent_spawn_context",
    "mark_agent_spawn_context_owed",
    "agent_spawn_context_owed_pending",
    "consume_agent_spawn_context_owed",
)


def _error(frame: dict):
    from kiro_crew.acp.client import AcpError, _raise_acp_error

    try:
        _raise_acp_error(frame)
    except AcpError as exc:
        return exc
    raise AssertionError("the frame raised nothing")


class _Chat:
    """A fresh chat session whose agentSpawn hook prints ``SPAWN-CONTEXT``.

    ``sent`` lists every prompt the turns sent and ``history`` the ones the backend
    still holds: each attempt is stored before the model is asked (but the attempt
    numbers in ``unstored``), and a rewind takes an unanswered one back out
    (``rewinds``: every time, never, or each rewind's answer in turn, ``"lost"`` for
    one applied whose answer never arrives). ``fail`` lists the errors the next
    attempts end on, before any output; ``stop_next`` ends the next prompt
    cancelled, ``stop_on_rewind`` presses Stop while the rewind is answered, and
    ``replace_on_rewind`` also puts a new session (``successor``) under the key.
    """

    def __init__(self, tmp_path, *, backend=ACP_BACKEND_KAS, rewinds=True, spawn_output=_SPAWN):
        from kiro_crew.config import KiroCrewConfig
        from kiro_crew.dashboard.chat_utils import effective_session_key
        from kiro_crew.session import FirstTurnState, SessionManager, _Session

        builder = MagicMock()
        builder.build_message.side_effect = lambda text, *_a, **_kw: (text, None)
        self.state, self.client = _runner_state(tmp_path, context_builder=builder)
        self.client.client = MagicMock(
            pop_pending_oauth_requests=MagicMock(return_value=[]),
            runtime=SimpleNamespace(acp_backend=backend, is_alive=lambda: True),
            session_id="acp-chat",
        )
        self.client.capabilities = capabilities_for(backend)
        self.client.kas_projected_agent = ""
        self.client.memory_mode = "persistent"
        self.client.is_process_alive = MagicMock(return_value=True)
        self.slot = _slot()
        self.fired: list[str] = []
        self.sent: list[str] = []
        self.history: list[str] = []
        self.fail: list[dict] = []
        self.unstored: set[int] = set()
        self.stop_next = False
        self.stop_on_rewind = False
        self.replace_on_rewind = False
        self._answered = True
        self.rewinds = rewinds
        self.manager = manager = SessionManager(KiroCrewConfig())
        for name in _SESSION_DEBTS:
            setattr(self.state.sessions, name, getattr(manager, name))
        self.state.sessions.is_provider_alive = AsyncMock(return_value=True)
        self.key = effective_session_key(self.slot)
        manager._sessions[self.key] = _Session(
            provider=self.client, first_turn=FirstTurnState.FRESH
        )

        async def _fire(event, *_a, **_kw):
            self.fired.append(event)
            if event == HOOK_EVENT_AGENT_SPAWN and spawn_output:
                return [SimpleNamespace(exit_code=0, stdout=spawn_output, hook_name="h")]
            return []

        self.state._hook_store = MagicMock(fire=AsyncMock(side_effect=_fire))
        self.client.stream = MagicMock(side_effect=self._stream)
        self.client.stream_command = MagicMock(side_effect=self._stream)
        self.client.discard_unanswered_prompt = AsyncMock(side_effect=self._rewind)

    async def _stream(self, prompt, *_a, **_kw):
        self.sent.append(str(prompt))
        self._stored = len(self.sent) not in self.unstored
        if self._stored:
            self.history.append(str(prompt))
        self._answered = False
        if self.fail:
            raise _error(self.fail.pop(0))
        self._answered = True
        if self.stop_next:
            self.stop_next = False
            yield _complete(stop_reason="cancelled")
            return
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Fix it.")
        yield _complete()

    async def _rewind(self) -> bool:
        from kiro_crew.session import FirstTurnState, _Session

        if self.stop_on_rewind or self.replace_on_rewind:
            self.slot._stop_generation = getattr(self.slot, "_stop_generation", 0) + 1
        if self.replace_on_rewind:
            self.successor = _Session(provider=MagicMock(), first_turn=FirstTurnState.FRESH)
            self.manager._sessions[self.key] = self.successor
        drops = self.rewinds.pop(0) if isinstance(self.rewinds, list) else self.rewinds
        if not drops or self._answered or not self._stored:
            return False
        self.history.pop()
        self._answered = True
        if drops == "lost":
            raise RuntimeError("the rewind's answer never arrived")
        return True

    async def ask(self, text: str = "what should we fix first?") -> None:
        """The person's message, and every re-send its turn queues."""
        self.slot._empty_response_retries = 2
        with (
            _quiet_sel(),
            patch("kiro_crew.dashboard.chat_runner._recovery_delay", new=AsyncMock()),
        ):
            await chat_runner._run_chat(self.state, self.slot, text)
            for _ in range(10):
                pending = [t for t in list(self.state._background_tasks) if not t.done()]
                if not pending:
                    break
                await asyncio.gather(*pending, return_exceptions=True)

    def spawn_blocks(self) -> list[int]:
        """How many times each sent prompt carries the agentSpawn output."""
        return [prompt.count(_SPAWN_BLOCK) for prompt in self.sent]

    def copies_held(self) -> int:
        """How many times the backend's history holds the agentSpawn output."""
        return sum(row.count(_SPAWN) for row in self.history)


@pytest.mark.asyncio
@pytest.mark.parametrize("frame", [_THROTTLE, _FIVE_XX], ids=["throttle", "server-error"])
async def test_a_first_prompt_sent_again_carries_the_agent_spawn_output(tmp_path, frame):
    # Given: a fresh chat whose first prompt fails before any output, twice
    chat = _Chat(tmp_path)
    chat.fail = [frame, frame]

    # When: the turn rewinds and re-sends it until it lands, then the person asks again
    await chat.ask()
    await chat.ask("and then?")

    # Then: every attempt carried the output once, the hooks ran once, and the
    # model reads it once
    assert chat.spawn_blocks() == [1, 1, 1, 0]
    assert chat.fired.count(HOOK_EVENT_AGENT_SPAWN) == 1
    assert chat.copies_held() == 1


@pytest.mark.asyncio
async def test_a_stop_during_the_rewind_owes_the_output_to_the_next_prompt(tmp_path):
    # Given: a fresh chat whose first prompt is throttled, and a Stop pressed while
    # the rewind is answered, so nothing is re-sent
    chat = _Chat(tmp_path)
    chat.fail = [_THROTTLE]
    chat.stop_on_rewind = True
    await chat.ask()
    chat.stop_on_rewind = False

    # When: the person asks again, twice
    await chat.ask("try again")
    await chat.ask("and then?")

    # Then: the next prompt carries the output, the one after it does not
    assert chat.spawn_blocks() == [1, 1, 0]
    assert chat.fired.count(HOOK_EVENT_AGENT_SPAWN) == 1
    assert chat.copies_held() == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", [ACP_BACKEND_KAS, ACP_BACKEND_KIRO], ids=["kas", "kiro-cli"])
async def test_a_failed_prompt_the_backend_kept_is_not_sent_twice(tmp_path, backend):
    # Given: a fresh chat whose backend keeps a failed prompt (no rewind)
    chat = _Chat(tmp_path, backend=backend, rewinds=False)
    chat.fail = [_THROTTLE]

    # When: its first prompt is throttled and re-sent
    await chat.ask()

    # Then: the copy the backend kept is the one the model reads
    assert chat.spawn_blocks() == [1, 0]
    assert chat.copies_held() == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("unheld", ["never-stored", "answer-lost"])
async def test_a_resend_the_backend_does_not_hold_still_owes_the_output(tmp_path, unheld):
    # Given: a fresh chat whose first prompt is throttled and rewound, and whose re-send
    # fails too: before the backend stored it, or rewound with the answer lost
    chat = _Chat(tmp_path, rewinds=[True, "lost" if unheld == "answer-lost" else True])
    chat.unstored = {2} if unheld == "never-stored" else set()
    chat.fail = [_THROTTLE, _FIVE_XX]

    # When: the turn sends it a third time, and it lands
    await chat.ask()

    # Then: the third attempt carries the output too, and the model reads it once
    assert chat.spawn_blocks() == [1, 1, 1]
    assert chat.copies_held() == 1


@pytest.mark.asyncio
async def test_a_rewind_answered_after_the_session_was_replaced_owes_its_successor_nothing(
    tmp_path,
):
    # Given: a fresh chat whose first prompt is throttled, and a reset that puts a new
    # session under the key, and stops the turn, while the rewind is answered
    chat = _Chat(tmp_path)
    chat.fail = [_THROTTLE]
    chat.replace_on_rewind = True

    # When: the rewind drops the prompt
    await chat.ask()

    # Then: the new session owes nothing
    assert chat.history == []
    assert chat.successor.agent_spawn_context_owed is False


@pytest.mark.asyncio
async def test_a_later_prompt_sent_again_carries_no_agent_spawn_output(tmp_path):
    # Given: a chat whose first prompt landed
    chat = _Chat(tmp_path)
    await chat.ask()

    # When: its second prompt is throttled, rewound and re-sent
    chat.fail = [_THROTTLE]
    await chat.ask("and then?")

    # Then: only the first prompt carried the output
    assert chat.spawn_blocks() == [1, 0, 0]
    assert chat.copies_held() == 1


@pytest.mark.asyncio
async def test_a_resent_first_prompt_whose_hooks_printed_nothing_has_no_hook_context(tmp_path):
    # Given: a fresh chat whose agentSpawn hook prints nothing
    chat = _Chat(tmp_path, spawn_output="")
    chat.fail = [_THROTTLE]

    # When: its first prompt is throttled, rewound and re-sent
    await chat.ask()

    # Then: neither attempt carries a hook context block
    assert len(chat.sent) == 2
    assert not any("[Hook context]" in prompt for prompt in chat.sent)


@pytest.mark.asyncio
async def test_a_stopped_first_prompt_leaves_its_copy_and_owes_nothing(tmp_path):
    # Given: a fresh chat whose first prompt the person stops; no retry rewinds it
    chat = _Chat(tmp_path)
    chat.stop_next = True
    await chat.ask()

    # When: the person asks again
    await chat.ask("and then?")

    # Then: the stopped prompt's copy is the one the model reads
    assert chat.spawn_blocks() == [1, 0]
    assert chat.fired.count(HOOK_EVENT_AGENT_SPAWN) == 1
    assert chat.copies_held() == 1


@pytest.mark.asyncio
async def test_a_resent_first_command_owes_no_agent_spawn_output(tmp_path):
    # Given: a fresh chat whose first message is a command the backend runs, which
    # goes out bare, without the hook context
    chat = _Chat(tmp_path)
    chat.fail = [_THROTTLE]

    # When: the command is throttled, rewound and re-sent, then the person asks
    await chat.ask("/compact")
    await chat.ask("and then?")

    # Then: no prompt carries the output, as before: the rewind dropped no copy of it
    assert chat.sent[:2] == ["/compact", "/compact"]
    assert chat.spawn_blocks() == [0, 0, 0]
