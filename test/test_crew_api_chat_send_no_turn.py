"""``POST /v1/crew/chats/{chat_id}/messages``: every way a message ends with no turn, and
which of them the answer calls ``no_turn``.

``no_turn`` is a promise that no turn will ever open for the message, so only an end that a
row of the chat proves gets it; every other end stays ``accepted``. ``crew`` and its engine
double are those of ``test_crew_api_chat_send``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from test_crew_api_chat_send import KEY, crew  # noqa: F401 - the fixture

from kiro_crew.acp.transport_errors import AcpAuthRequired
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard import crew_api_chat_items as items_mod
from kiro_crew.dashboard import crew_api_chat_send as send
from kiro_crew.dashboard import crew_api_chat_stream as stream
from kiro_crew.dashboard import crew_api_idempotency as idem
from kiro_crew.dashboard import gateway_notice as gn
from kiro_crew.dashboard.chat_api import turn_stop
from kiro_crew.dashboard.chat_turn import queue_cycle
from kiro_crew.slack.code_channels import binding
from kiro_crew.testing.wait import async_wait_until, await_until


def _became(sent: dict[str, Any]) -> tuple[str, str | None]:
    return sent["status"], sent["response_id"]


def _item_roles(slot: Any) -> list[str]:
    """The roles of the message items ``GET /v1/crew/chats/{chat_id}/items`` builds from
    the chat's rows: what a client that reads the items sees of a ``no_turn`` message."""
    built = items_mod._items(slot.loaded_messages(), b"k", "h")
    return [item["role"] for item in built if item["type"] == "message"]


def _held_start(crew: Any) -> asyncio.Event:  # noqa: F811
    """Hold every turn's session start until the event is set."""
    held, made = asyncio.Event(), crew.state.sessions.get_or_create.return_value

    async def _start(*_args: Any, **_kwargs: Any) -> Any:
        await held.wait()
        return made

    crew.state.sessions.get_or_create = _start
    return held


# ── certain: no turn will ever open ──────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    ["/clear", "/help", "/quit", "/goal", "/workflow", "/agent nobody", "/prompts get nothing"],
)
async def test_a_command_the_dashboard_answers_is_no_turn(crew, text) -> None:  # noqa: F811
    slot, chat = crew.chat()
    sent = await crew.post(chat, {"text": text}, headers=KEY)
    assert _became(sent) == ("no_turn", None)
    await crew.settle(slot)
    assert crew.engine.prompts == []
    assert stream.book(crew.state).expected == {}
    assert await crew.post(chat, {"text": text}, headers=KEY) == sent
    assert [m["role"] for m in slot.messages].count("user") == 1
    # The command's reply is an item.
    assert _item_roles(slot) == ["user", "assistant"]


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["hello", "/goal"])
async def test_a_run_that_fails_before_its_turn_starts_is_no_turn(
    crew, monkeypatch, text  # noqa: F811
) -> None:
    """A 202, as the chat holds the message and its error row: an error answer would say
    that nothing was sent, and only a 2xx is kept for the key."""
    slot, chat = crew.chat()

    async def _broken(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("broken")

    monkeypatch.setattr(chat_runner, "_handle_goal_command", _broken)
    monkeypatch.setattr(chat_runner, "_refresh_genuine_turn_allowances", _broken)
    sent = await crew.post(chat, {"text": text}, headers=KEY)
    assert _became(sent) == ("no_turn", None)
    await crew.settle(slot)
    assert crew.engine.prompts == []
    assert [
        m["role"] for m in slot.messages if (m.get("meta") or {}).get(queue_cycle.TURN_FAILED_META)
    ] == ["error"]
    assert await crew.post(chat, {"text": text}, headers=KEY) == sent
    # The error is only in the chat's own record, not an item.
    assert _item_roles(slot) == ["user"]


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["name", "worktree"])
async def test_a_chat_that_cannot_run_is_no_turn(crew, monkeypatch, why) -> None:  # noqa: F811
    if why == "name":
        slot = crew.bots_chat(monkeypatch)
        # The name turns unsafe once the chat holds the message, so the turn refuses it.
        monkeypatch.setattr(
            "kiro_crew.members.external_text_requires_redaction",
            lambda _text: any(m["role"] == "user" for m in slot.messages),
        )
    else:
        slot, _chat = crew.chat()
        monkeypatch.setattr(binding, "notify_turn_prepare", AsyncMock(return_value=False))
    sent = await crew.post(crew.id_of(slot), headers=KEY)
    assert _became(sent) == ("no_turn", None)
    await crew.settle(slot)
    assert crew.engine.prompts == []
    # The refusal is only in the chat's own record, not an item.
    notices = [
        (m.get("meta") or {}).get(gn.GATEWAY_NOTICE_META_KEY)
        for m in slot.loaded_messages()
        if m["role"] == "error"
    ]
    assert notices == [
        (
            gn.GATEWAY_NOTICE_CREW_NAME_UNDISPATCHABLE
            if why == "name"
            else gn.GATEWAY_NOTICE_CODE_CHANNEL_WORKTREE_NOT_READY
        )
    ]
    assert _item_roles(slot) == ["user"]
    assert await crew.post(crew.id_of(slot), headers=KEY) == sent
    assert [m["role"] for m in slot.loaded_messages()].count("user") == 1


@pytest.mark.asyncio
async def test_a_run_that_ends_during_the_last_save_is_no_turn(
    crew, monkeypatch  # noqa: F811
) -> None:
    """No turn opened in time, and the run ends just after: the answer is still sure."""
    _slot, chat = crew.chat()
    monkeypatch.setattr(send, "OPEN_WAIT_SECS", 0)
    held, real_goal, real_stored = asyncio.Event(), chat_runner._handle_goal_command, send._stored
    calls: list[str] = []

    async def _slow(*args: Any) -> None:
        await held.wait()
        await real_goal(*args)

    async def _stored(target: Any, message_id: str) -> bool:
        calls.append(message_id)
        if len(calls) == 2:
            held.set()
            await async_wait_until(lambda: send._settled_without_a_turn(target.slot, message_id))
        return await real_stored(target, message_id)

    monkeypatch.setattr(chat_runner, "_handle_goal_command", _slow)
    monkeypatch.setattr(send, "_stored", _stored)
    assert _became(await crew.post(chat, {"text": "/goal"})) == ("no_turn", None)
    assert len(calls) == 2


# ── not certain: ``accepted`` or ``queued`` ──────────────────────────────────


@pytest.mark.asyncio
async def test_a_first_answer_of_accepted_is_kept_when_the_run_then_ends(
    crew, monkeypatch  # noqa: F811
) -> None:
    slot, chat = crew.chat()
    monkeypatch.setattr(send, "OPEN_WAIT_SECS", 0)
    held, real_goal = asyncio.Event(), chat_runner._handle_goal_command

    async def _slow(*args: Any) -> None:
        await held.wait()
        await real_goal(*args)

    monkeypatch.setattr(chat_runner, "_handle_goal_command", _slow)
    try:
        sent = await crew.post(chat, {"text": "/goal"}, headers=KEY)
        assert _became(sent) == ("accepted", None)
    finally:
        held.set()
    await crew.settle(slot)
    assert send._settled_without_a_turn(slot, sent["id"])
    assert await crew.post(chat, {"text": "/goal"}, headers=KEY) == sent


@pytest.mark.asyncio
async def test_a_retry_with_no_kept_answer_is_accepted_for_a_command(
    crew, monkeypatch  # noqa: F811
) -> None:
    slot, chat = crew.chat()
    real, kept = idem.IdempotencyStore.save, []

    def _first_only(self: Any, *args: Any) -> None:
        """Keep the key and not its answer, as a gateway that stops in between does."""
        if not kept:
            real(self, *args)
        kept.append(args)

    monkeypatch.setattr(idem.IdempotencyStore, "save", _first_only)
    first = await crew.post(chat, {"text": "/clear"}, headers=KEY)
    assert _became(first) == ("no_turn", None)
    await crew.settle(slot)
    again = await crew.post(chat, {"text": "/clear"}, headers=KEY)
    assert (again["id"], *_became(again)) == (first["id"], "accepted", None)


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["engine", "sign-in"])
async def test_an_engine_that_does_not_start_is_not_called_no_turn(crew, why) -> None:  # noqa: F811
    slot, chat = crew.chat()
    exc = AcpAuthRequired("sign in") if why == "sign-in" else RuntimeError("no engine")
    made, crew.state.sessions.get_or_create = (
        crew.state.sessions.get_or_create,
        AsyncMock(side_effect=exc),
    )
    sent = await crew.post(chat)
    assert sent["status"] in ("accepted", "queued") and sent["response_id"] is None
    crew.state.sessions.get_or_create = made
    slot._queue.clear()


@pytest.mark.asyncio
async def test_a_stop_before_the_turn_opens_is_accepted(crew) -> None:  # noqa: F811
    slot, chat = crew.chat()
    held = _held_start(crew)
    post = asyncio.ensure_future(crew.post(chat))
    await async_wait_until(lambda: getattr(slot, "_preparing_turn", None) is not None)
    await async_wait_until(lambda: turn_stop._cancel_preparing_runner(slot, slot._preparing_turn))
    assert _became(await await_until(post)) == ("accepted", None)
    held.set()
    await crew.settle(slot)
    assert crew.engine.prompts == []


@pytest.mark.asyncio
async def test_the_idle_sweeps_error_row_is_not_no_turn(crew, monkeypatch) -> None:  # noqa: F811
    """The sweep writes the same error for a turn that may still run, and this one does."""
    slot, chat = crew.chat()
    held = _held_start(crew)
    monkeypatch.setattr(send, "OPEN_WAIT_SECS", 0)
    real = send._until_known

    async def _swept(*args: Any) -> None:
        # Written before the gateway looks at the chat.
        queue_cycle.note_message_failed_before_start(slot, turn_failed=False)
        await real(*args)

    monkeypatch.setattr(send, "_until_known", _swept)
    try:
        assert _became(await crew.post(chat)) == ("accepted", None)
    finally:
        held.set()
    await crew.settle(slot)
    assert len(crew.engine.prompts) == 1


@pytest.mark.asyncio
async def test_a_refused_prompt_file_is_accepted(crew, monkeypatch) -> None:  # noqa: F811
    """Its row carries no mark, so nothing tells it from another notice."""
    _slot, chat = crew.chat()

    async def _refused(message: str, *_args: Any, **_kwargs: Any) -> tuple[str, str]:
        return message, "blocked"

    monkeypatch.setattr(chat_runner, "_expand_prompt_mention_off_loop", _refused)
    assert _became(await crew.post(chat, {"text": "@secret"})) == ("accepted", None)
    assert crew.engine.prompts == []


@pytest.mark.asyncio
async def test_a_command_that_waits_is_queued(crew) -> None:  # noqa: F811
    slot, chat = crew.chat()
    await crew.running(slot)
    sent = await crew.post(chat, {"text": "/clear"}, headers=KEY)
    assert _became(sent) == ("queued", None)
    # A waiting message is not an item yet.
    assert "/clear" not in str(items_mod._items(slot.loaded_messages(), b"k", "h"))
    await crew.settle(slot)
    assert send._settled_without_a_turn(slot, sent["id"])
    assert await crew.post(chat, {"text": "/clear"}, headers=KEY) == sent


@pytest.mark.asyncio
async def test_a_command_that_opens_a_turn_is_started(crew, tmp_path) -> None:  # noqa: F811
    slot, chat = crew.chat()
    prompts = Path(tmp_path) / "project" / ".kiro" / "prompts"
    prompts.mkdir(parents=True)
    (prompts / "greet.md").write_text("say hello", encoding="utf-8")
    slot.project = str(Path(tmp_path) / "project")
    sent = await crew.post(chat, {"text": "/prompts get greet"})
    assert sent["status"] == "started" and sent["response_id"].startswith("resp_")
    await crew.settle(slot)
    assert len(crew.engine.prompts) == 1


# ── whose row it is ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("between", ["user", "nudge", "inject", "tool", "subagent"])
def test_only_the_messages_own_run_counts(between) -> None:
    """A later run's rows, and those of a run that worked, say nothing of this message."""
    mine = "msg_" + "a" * 32

    class _Slot:
        rows: list[dict[str, Any]] = []

        def loaded_messages(self) -> list[dict[str, Any]]:
            return self.rows

    slot = _Slot()
    own = {"role": "user", "content": "hi", "meta": {"sendId": mine}}
    reply = {"role": "assistant", "content": "done", "meta": {"localCommand": True}}
    failed = {"role": "error", "content": "no", "meta": {"turn_failed": True}}
    signed_out = {"role": "error", "content": "no", "meta": {gn.GATEWAY_NOTICE_META_KEY: "other"}}
    for row in (reply, failed):
        slot.rows = [own, row]
        assert send._settled_without_a_turn(slot, mine)
        slot.rows = [own, {"role": between, "content": "x"}, row]
        assert not send._settled_without_a_turn(slot, mine)
        slot.rows = [row, own]
        assert not send._settled_without_a_turn(slot, mine)
        slot.rows = [row]
        assert not send._settled_without_a_turn(slot, mine)
    slot.rows = [own, signed_out]
    assert not send._settled_without_a_turn(slot, mine)
