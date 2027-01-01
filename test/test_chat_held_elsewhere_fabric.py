"""A chat whose session another engine process holds: what its turn does.

KAS refuses the prompt before it takes anything of it, so the chat's own retry ladder
sends the same message again until it is taken, and the message runs once. Driven through
a real ``_run_chat`` on a real session record, with a backend that stores only the prompts
it takes and a clock that only the ladder's waits move. How the refusal is recognised, and
how an engine of this gateway lets the session go, is ``test_acp_held_elsewhere_fabric.py``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock

import pytest
import test_worker_recovery_hold_stop as worker_hold
from chat_runner_coverage_helpers import _errors, _quiet_sel
from chat_test_helpers import drain_background_tasks
from test_resent_first_turn_spawn_context import _SPAWN, _Chat

from kiro_crew.acp.client import AcpError
from kiro_crew.acp.held_elsewhere_fabric import SessionHeldElsewhere
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard import gateway_notice as gn
from kiro_crew.dashboard import worker_recovery
from kiro_crew.dashboard.chat_handlers import stop_slot_turn, unsent_resend
from kiro_crew.dashboard.chat_turn import acp_recovery
from kiro_crew.llm_helpers import TRANSIENT_RETRIES, stream_and_collect
from kiro_crew.llm_helpers_parts import backend_errors
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.synthetic_credentials import github_classic

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_isolated_home = worker_hold._isolated_home

HOLDER = " (node, pid 4242)"
#: How long KAS lets a hold stand after the holder last renewed it.
ENGINE_HOLD_SECS = 135.0


def _refusal(holder: str = HOLDER, *, closing: bool = False) -> SessionHeldElsewhere:
    error = {"code": -32000, "message": "held"}
    return SessionHeldElsewhere("sess-1", holder, error, closing=closing)


def _first(sends: int) -> Callable[[_HeldChat], bool]:
    return lambda chat: len(chat.sent) <= sends


def _for_good(_chat: _HeldChat) -> bool:
    return True


class _HeldChat(_Chat):
    """A chat whose engine refuses each send while ``held`` says so, and then answers."""

    def __init__(
        self,
        tmp_path: Any,
        monkeypatch: pytest.MonkeyPatch,
        held: Callable[[_HeldChat], bool],
        *,
        holder: str = HOLDER,
        closing: bool = False,
        other_errors: int = 0,
        spawn_output: str = "",
    ) -> None:
        super().__init__(tmp_path, spawn_output=spawn_output)
        self.held = held
        self.holder = holder
        #: Whether an engine of this gateway closes the session as it refuses.
        self.closing = closing
        #: How many sends end on another error before the first refusal.
        self.other_errors = other_errors
        self.waited = 0.0
        #: Runs while the ladder waits for its next send.
        self.in_the_wait: Callable[[], None] = lambda: None
        self.canary = AsyncMock(return_value="pong")
        self.client.set_model = AsyncMock()
        self.client.served_model = "primary"
        self._clock = ManualClock()
        for module in (acp_recovery, backend_errors):
            self._clock.install(monkeypatch, module)
        monkeypatch.setattr(chat_runner, "_recovery_delay", self._wait)
        monkeypatch.setattr(chat_runner, "run_bg_oneliner", self.canary)
        monkeypatch.setattr(chat_runner, "_agent_fallback_chain", lambda: ("fb-a", "fb-b"))

    async def _wait(self, delay: float) -> None:
        self.waited += delay
        self._clock.advance(delay)
        self.in_the_wait()

    async def _stream(self, prompt: Any, *args: Any, **kwargs: Any) -> Any:
        self.sent.append(str(prompt))
        if len(self.sent) <= self.other_errors:
            raise AcpError("The model backend answered HTTP 500.", transient=True)
        if self.held(self):
            self._stored = self._answered = False
            raise _refusal(self.holder, closing=self.closing)
        self.sent.pop()
        async for event in super()._stream(prompt, *args, **kwargs):
            yield event

    async def send(self, text: str = "hello", **kwargs: Any) -> None:
        """A person's message, and every re-send its turn queues."""
        with _quiet_sel():
            await chat_runner._run_chat(
                self.state, self.slot, text, _directive_user_origin=True, **kwargs
            )
            await drain_background_tasks(self.state)

    def rows(self, role: str) -> list[dict[str, Any]]:
        return [row for row in self.slot.messages if row.get("role") == role]

    def resume(self) -> str | None:
        """The message a press on Resume sends again, if it is not the general body."""
        resend = unsent_resend(self.slot.messages, self.slot._unsent_resends)
        return None if resend is None else resend[0]


@pytest.mark.asyncio
async def test_a_session_our_own_engine_let_go_takes_the_second_send(tmp_path, monkeypatch):
    """The refusal closed it there, so there is nobody to name and nothing to do."""
    chat = _HeldChat(tmp_path, monkeypatch, _first(1), closing=True)

    await chat.send("hello")

    assert chat.sent == ["hello", "hello"]
    assert chat.history == ["hello"]
    assert [row["content"] for row in chat.rows("assistant")] == ["Fix it."]
    assert chat.rows("error") == chat.rows("notice") == []
    chat.state.sessions.reset.assert_not_awaited()
    assert chat.slot._transient_5xx_retries == 0


@pytest.mark.asyncio
async def test_another_program_is_named_and_the_message_goes_when_its_hold_ends(
    tmp_path, monkeypatch
):
    chat = _HeldChat(tmp_path, monkeypatch, lambda chat: chat.waited < ENGINE_HOLD_SECS)

    await chat.send("hello")

    assert chat.history == ["hello"]
    assert [row["content"] for row in chat.rows("assistant")] == ["Fix it."]
    # One row for the whole wait, and no row about a connection that never failed.
    [row] = chat.rows("notice")
    minutes = backend_errors.CONNECTION_RECOVERY_WINDOW_SECS / 60
    assert row["content"] == (
        "This chat is open in another program (node, pid 4242). "
        f"Your message waits up to {minutes:.0f} minutes for it to close there."
    )
    assert row["meta"]["notice"] == gn.GATEWAY_NOTICE_SESSION_HELD_ELSEWHERE
    assert row["meta"]["notice_args"] == {"holder": HOLDER}
    assert chat.rows("error") == []
    # Told before the first re-send, not after it.
    assert chat.slot.messages.index(row) < chat.slot.messages.index(chat.rows("inject")[0])


@pytest.mark.asyncio
@pytest.mark.parametrize("other_errors", [1, 2, 3])
async def test_errors_before_it_do_not_hide_the_program(tmp_path, monkeypatch, other_errors):
    """The ladder's count is shared by every error that its re-sends meet."""
    chat = _HeldChat(tmp_path, monkeypatch, _first(other_errors + 2), other_errors=other_errors)

    await chat.send("hello")

    assert chat.history == ["hello"]
    assert len(chat.rows("error")) == other_errors
    [row] = chat.rows("notice")
    assert HOLDER in row["content"]


@pytest.mark.asyncio
async def test_an_error_before_it_does_not_make_our_own_engine_a_program(tmp_path, monkeypatch):
    chat = _HeldChat(tmp_path, monkeypatch, _first(2), closing=True, other_errors=1)

    await chat.send("hello")

    assert (chat.history, chat.rows("notice")) == (["hello"], [])


@pytest.mark.asyncio
async def test_another_program_that_takes_the_chat_over_is_named_too(tmp_path, monkeypatch):
    chat = _HeldChat(tmp_path, monkeypatch, _first(4))
    chat.in_the_wait = lambda: setattr(chat, "holder", " (pid 99)")

    await chat.send("hello")

    named = [row["meta"]["notice_args"]["holder"] for row in chat.rows("notice")]
    assert (chat.history, named) == (["hello"], [HOLDER, " (pid 99)"])


@pytest.mark.asyncio
async def test_a_program_that_stays_ends_the_wait_on_one_card_that_names_it(tmp_path, monkeypatch):
    chat = _HeldChat(tmp_path, monkeypatch, _for_good)

    await chat.send("hello")

    assert chat.waited > ENGINE_HOLD_SECS
    [card] = chat.rows("error")
    assert card["content"] == (
        "Error: This chat is open in another program (node, pid 4242), and only one program "
        "at a time can run it. Close it there, then send your message again."
    )
    assert not {"kind", "notice"} & set(card["meta"])
    # No other model clears it, and Resume sends the message that was never taken.
    chat.client.set_model.assert_not_awaited()
    assert chat.resume() == "hello"
    assert (chat.history, chat.slot._queue, chat.slot._transient_5xx_retries) == ([], [], 0)


@pytest.mark.asyncio
async def test_a_chat_held_through_two_waits_keeps_its_conversation(tmp_path, monkeypatch):
    """Two spent ladders in a row read as a conversation the model chokes on."""
    chat = _HeldChat(tmp_path, monkeypatch, _for_good)

    await chat.send("hello")
    await chat.send("are you there?")

    # Each message that waits says so, and ends on a card of its own.
    assert len(chat.rows("notice")) == len(chat.rows("error")) == 2
    chat.canary.assert_not_awaited()
    chat.state.sessions.discard_conversation.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_stop_in_the_wait_ends_it_with_no_row_of_its_own(tmp_path, monkeypatch):
    """The Stop writes its card, and nothing was wrong with the connection."""
    chat = _HeldChat(tmp_path, monkeypatch, _for_good)
    chat.in_the_wait = lambda: setattr(chat.slot, "_stop_generation", 1)

    await chat.send("hello")

    assert chat.sent == ["hello"]
    assert (len(chat.rows("notice")), chat.rows("error")) == (1, [])
    assert (chat.slot._queue, chat.slot._transient_5xx_retries) == ([], 0)


@pytest.mark.asyncio
async def test_a_stop_while_a_workers_retry_is_held_writes_no_row_either(tmp_path, monkeypatch):
    """A dispatched worker waits outside its turn, where the Stop finds no turn to end."""
    state, slot, turn, started = worker_hold._setup(tmp_path, monkeypatch)
    turn._agent_spawn_context_sent = False

    await chat_runner._on_acp_transient_retry(turn, _refusal())
    recovery = worker_recovery.recovery(state)
    if recovery.task:
        recovery.task.cancel()
    assert worker_recovery.holding(state, slot)
    await stop_slot_turn(state, slot)
    await recovery._release_hold(slot.key)

    assert (_errors(slot), slot._queue, started) == ([], [], [])
    assert slot._transient_5xx_retries == 0


@pytest.mark.asyncio
async def test_a_nested_prompt_ends_on_the_card_that_names_the_program(tmp_path, monkeypatch):
    """A prompt template's turn queues no retry, so its one row has to say who it is."""
    chat = _HeldChat(tmp_path, monkeypatch, _for_good)

    await chat.send("hello", _prompt_depth=1)

    assert len(chat.sent) == 1
    [card] = chat.rows("error")
    assert HOLDER in card["content"]


@pytest.mark.asyncio
async def test_the_message_sent_again_carries_the_start_hooks_output_again(tmp_path, monkeypatch):
    """Only a session's first prompt carries it, and the engine kept none of that prompt."""
    refused = (1, 2, 4)
    chat = _HeldChat(
        tmp_path, monkeypatch, lambda chat: len(chat.sent) in refused, spawn_output=_SPAWN
    )

    await chat.send("hello")
    await chat.send("and then?")

    assert chat.spawn_blocks() == [1, 1, 1, 0, 0]
    assert chat.copies_held() == 1


@pytest.mark.asyncio
async def test_a_stop_as_the_first_prompt_is_refused_still_owes_that_output(tmp_path, monkeypatch):
    def stopped_as_it_is_refused(chat: _HeldChat) -> bool:
        chat.slot._stop_generation = 1
        return len(chat.sent) == 1

    chat = _HeldChat(tmp_path, monkeypatch, stopped_as_it_is_refused, spawn_output=_SPAWN)

    await chat.send("hello")
    await chat.send("and then?")

    assert chat.spawn_blocks() == [1, 1]
    assert chat.history[0].endswith("and then?") and chat.copies_held() == 1


@pytest.mark.asyncio
async def test_a_program_name_that_looks_like_a_key_is_not_shown(tmp_path, monkeypatch):
    """Another program wrote it."""
    key = github_classic()
    chat = _HeldChat(tmp_path, monkeypatch, _for_good, holder=f" ({key}, pid 4242)")

    await chat.send("hello")

    shown = [*chat.rows("notice"), *chat.rows("error")]
    assert len(shown) == 2 and key not in str(shown)


@pytest.mark.asyncio
async def test_an_unattended_turn_changes_no_model_and_ends_on_the_refusal(monkeypatch):
    """The swap would be real, and the engine would refuse the next send the same."""
    for name in ("throttle_retry_delay", "transient_retry_delay"):
        monkeypatch.setattr(f"kiro_crew.llm_helpers.{name}", lambda *_a, **_k: 0.0)
    provider = AsyncMock(served_model="primary")
    provider.available_models = lambda: [{"modelId": "fb-1"}]
    sent: list[str] = []

    async def stream(message: str, **_kwargs: Any) -> Any:
        sent.append(message)
        if len(sent) <= refusals:
            raise _refusal()
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Posted.")
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    provider.stream = stream
    refusals = 1
    assert await stream_and_collect(provider, "post it", fallback_models=["fb-1"]) == "Posted."

    sent.clear()
    refusals = TRANSIENT_RETRIES + 3
    with pytest.raises(SessionHeldElsewhere):
        await stream_and_collect(provider, "post it", fallback_models=["fb-1"])
    assert len(sent) == TRANSIENT_RETRIES + 1
    provider.set_model.assert_not_awaited()
