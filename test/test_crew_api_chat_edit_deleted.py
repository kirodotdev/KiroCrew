"""``PATCH /v1/crew/chats/{chat_id}`` on a chat that is permanently deleted meanwhile.

The delete is forced at one point of the request, never timed. Whatever that point is, the
chat's file stays deleted and the answer is not a success.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from real_dashboard_state import _settle_real_dashboard_states  # noqa: F401 -- autouse fixture
from test_crew_api_chat_edit import _chat, _id, _patch, world  # noqa: F401 -- fixture
from test_crew_api_chat_edit_kinds import (  # noqa: F401 -- fixture
    CHANGES,
    HELD,
    READ_ONLY,
    _dashboard,
    _reopened_chat,
    home,
)
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture

from kiro_crew.dashboard import crew_api_chat_edit as edit_mod
from kiro_crew.dashboard import crew_api_conversations
from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
from kiro_crew.history import ConversationLog
from kiro_crew.transcript_witness import TranscriptWitness

KEY = "dashboard:old"


def _file(home) -> bytes | None:  # noqa: F811
    path = home.state.conversation_log._path(KEY)
    return path.read_bytes() if path.exists() else None


def _held(slot: Any) -> tuple[Any, ...]:
    return (
        slot.title,
        slot._titled,
        slot._title_origin,
        slot.agent,
        slot.agent_kind,
        slot.model,
        slot.jev_route,
    )


def _delete_before_write(monkeypatch, number: int) -> list[str]:
    """Delete the chat as its write *number* starts, before that write takes the lock.
    Returns the keys written to, in order."""
    writes: list[str] = []
    write = ConversationLog.update_metadata_if

    def _write(self: ConversationLog, key: str, *args: Any, **kwargs: Any) -> bool:
        writes.append(key)
        if len(writes) == number:
            assert self.delete_session(KEY)
        return write(self, key, *args, **kwargs)

    monkeypatch.setattr(ConversationLog, "update_metadata_if", _write)
    return writes


async def _writes_of(home, monkeypatch, field: str) -> int:  # noqa: F811
    """How many writes one change of *field* makes to the chat's file."""
    slot = await _reopened_chat(home)
    with monkeypatch.context() as patch:
        writes = _delete_before_write(patch, 0)
        status, body = await _patch(home, {field: CHANGES[field]}, _id(slot))
    assert status == 200, body
    assert set(writes) == {KEY}
    del home.state._slots[slot.key]
    assert await asyncio.to_thread(home.state.conversation_log.delete_session, KEY)
    return len(writes)


@pytest.mark.asyncio
@pytest.mark.parametrize("field", CHANGES)
async def test_a_chat_deleted_before_the_change_is_not_changed(
    home, monkeypatch, field  # noqa: F811
) -> None:
    slot = await _reopened_chat(home)
    before = _held(slot)

    async def _deleted_meanwhile(*_args: Any) -> None:
        assert await asyncio.to_thread(home.state.conversation_log.delete_session, KEY)

    monkeypatch.setattr(crew_api_conversations, "audit", _deleted_meanwhile)
    status, body = await _patch(home, {field: CHANGES[field]}, _id(slot))
    assert (status, body["error"]["code"]) == READ_ONLY
    assert (_held(slot), _file(home)) == (before, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("field", CHANGES)
async def test_a_chat_deleted_and_closed_meanwhile_is_not_found(
    home, monkeypatch, field  # noqa: F811
) -> None:
    slot = await _reopened_chat(home)
    write = ConversationLog.update_metadata_if

    def _write(self: ConversationLog, *args: Any, **kwargs: Any) -> bool:
        if home.state._slots.pop(slot.key, None) is not None:
            assert self.delete_session(KEY)
        return write(self, *args, **kwargs)

    monkeypatch.setattr(ConversationLog, "update_metadata_if", _write)
    status, body = await _patch(home, {field: CHANGES[field]}, _id(slot))
    assert (status, body["error"]["code"], _file(home)) == (404, "not_found", None)


@pytest.mark.asyncio
@pytest.mark.parametrize("field", CHANGES)
async def test_a_chat_deleted_right_before_a_write_is_not_written_again(
    home, monkeypatch, field  # noqa: F811
) -> None:
    """At each write the change makes: the look at the file is under the write's own lock."""
    count = await _writes_of(home, monkeypatch, field)
    assert count >= 1
    for number in range(1, count + 1):
        slot = await _reopened_chat(home)
        before = _held(slot)
        with monkeypatch.context() as patch:
            _delete_before_write(patch, number)
            status, body = await _patch(home, {field: CHANGES[field]}, _id(slot))
        assert _file(home) is None, number
        assert (status, body["error"]["code"]) == READ_ONLY, number
        assert _held(slot) == before, number
        # Nor does the dashboard's next save of the chat bring the file back.
        slot._dirty = True
        await asyncio.to_thread(_save_slot_to_history, home.state, slot)
        assert _file(home) is None, number
        del home.state._slots[slot.key]


@pytest.mark.asyncio
@pytest.mark.parametrize("field", CHANGES)
async def test_a_chat_deleted_after_the_change_is_not_a_success(
    home, monkeypatch, field  # noqa: F811
) -> None:
    slot = await _reopened_chat(home)
    answer = edit_mod._answer

    async def _deleted_meanwhile(*args: Any) -> Any:
        assert await asyncio.to_thread(home.state.conversation_log.delete_session, KEY)
        return await answer(*args)

    monkeypatch.setattr(edit_mod, "_answer", _deleted_meanwhile)
    status, body = await _patch(home, {field: CHANGES[field]}, _id(slot))
    assert (status, body["error"]["code"]) == READ_ONLY
    assert (getattr(slot, HELD[field]), _file(home)) == (CHANGES[field], None)


@pytest.mark.asyncio
@pytest.mark.parametrize("field", CHANGES)
async def test_a_new_file_in_place_of_the_deleted_one_is_left_alone(
    home, monkeypatch, field  # noqa: F811
) -> None:
    slot = await _reopened_chat(home)
    before = _held(slot)
    log = home.state.conversation_log
    write = ConversationLog.update_metadata_if
    replaced: list[bytes | None] = []

    def _write(self: ConversationLog, key: str, *args: Any, **kwargs: Any) -> bool:
        if not replaced:
            path = log._path(KEY)
            line = path.read_text(encoding="utf-8").splitlines()[0]
            made = str(log.get_metadata(KEY)["created_at"])
            path.write_text(line.replace(made, "2001-01-01T00:00:00") + "\n", encoding="utf-8")
            replaced.append(_file(home))
        return write(self, key, *args, **kwargs)

    monkeypatch.setattr(ConversationLog, "update_metadata_if", _write)
    status, body = await _patch(home, {field: CHANGES[field]}, _id(slot))
    assert (status, body["error"]["code"]) == READ_ONLY
    assert (_held(slot), [_file(home)]) == (before, replaced)


@pytest.mark.asyncio
async def test_a_language_model_picked_meanwhile_is_not_taken_back(
    home, monkeypatch  # noqa: F811
) -> None:
    slot = await _reopened_chat(home)
    save = edit_mod._llm_saved

    async def _picked_meanwhile(state: Any, slot: Any, keeps: Any) -> bool:
        assert await asyncio.to_thread(state.conversation_log.delete_session, KEY)
        saved = await save(state, slot, keeps)
        slot.model = "model-b"
        slot._model_pick_gen += 1
        return saved

    monkeypatch.setattr(edit_mod, "_llm_saved", _picked_meanwhile)
    status, body = await _patch(home, {"llm": "model-a"}, _id(slot))
    assert (status, body["error"]["code"]) == READ_ONLY
    assert (slot.model, _file(home)) == ("model-b", None)


@pytest.mark.asyncio
@pytest.mark.parametrize("has_a_file", [True, False])
async def test_the_dashboards_own_rename_does_not_ask_for_the_file(
    home, monkeypatch, has_a_file  # noqa: F811
) -> None:
    """The dashboard passes no witness: a chat with no file gets one, as before."""

    def _asked(*_args: Any, **_kwargs: Any) -> bool:
        raise AssertionError("the dashboard's rename asked for the file")

    for name in ("read", "update_metadata_if"):
        monkeypatch.setattr(TranscriptWitness, name, _asked)
    slot = _chat(home, "plain")
    log = home.state.conversation_log
    if not has_a_file:
        assert await asyncio.to_thread(log.delete_session, "dashboard:plain")
    async with _dashboard(home) as client:
        answer = await client.patch("/api/chat/slots/plain/title", json={"title": "Renamed"})
        assert answer.status == 200, await answer.text()
    line = await asyncio.to_thread(log.get_metadata, "dashboard:plain")
    assert (slot.title, line["title"]) == ("Renamed", "Renamed")
