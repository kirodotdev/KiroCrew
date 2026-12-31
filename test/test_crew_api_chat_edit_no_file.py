"""``PATCH /v1/crew/chats/{chat_id}`` never starts a chat's file.

A chat with no file is one that was never saved or one that was deleted, and nothing in this
process tells the two apart when another gateway on the same folder did the deleting. Every
cell here is one way a chat got its file (or none), one thing that happened to that file
since, and one field.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from real_dashboard_state import _settle_real_dashboard_states  # noqa: F401 -- autouse fixture
from test_crew_api_chat_edit import _chat, _id, _patch, world  # noqa: F401 -- fixture
from test_crew_api_chat_edit_kinds import (  # noqa: F401 -- fixture
    CHANGES,
    HELD,
    NOT_FOUND,
    READ_ONLY,
    SAVED,
    _after_restart,
    _dashboard,
    _files,
    _reopened_chat,
    home,
)
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture

from kiro_crew.dashboard.chat_handlers import _persist_birth_line
from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.history import ConversationLog

#: The change made first, where a cell needs one: never equal to the one under test.
EARLIER = {"title": "Earlier", "llm": "model-earlier"}


async def _never_saved(home, field: str) -> Any:  # noqa: F811
    slot = home.state.get_or_create_slot("fresh")
    slot.agent, slot.agent_kind, slot.title = "kirocrew", "template", "Plan"
    return slot


async def _new_chat(home, field: str) -> Any:  # noqa: F811
    """Its creation wrote the file, and the open chat keeps no note of that."""
    slot = await _never_saved(home, field)
    assert await _persist_birth_line(home.state, slot)
    assert not slot._disk_meta_observed
    return slot


async def _changed_once(home, field: str) -> Any:  # noqa: F811
    slot = await _new_chat(home, field)
    status, body = await _patch(home, {field: EARLIER[field]}, _id(slot))
    assert status == 200, body
    return slot


async def _with_a_message(home, field: str) -> Any:  # noqa: F811
    slot = await _never_saved(home, field)
    slot.append("user", "hello")
    assert await asyncio.to_thread(_save_slot_to_history, home.state, slot)
    return slot


async def _from_history(home, field: str) -> Any:  # noqa: F811
    return await _reopened_chat(home)


async def _nothing(home, slot: Any) -> None:  # noqa: F811
    pass


async def _deleted_elsewhere(home, slot: Any) -> None:  # noqa: F811
    """Another gateway's delete: the file goes, and nothing here is told."""
    path = home.state.conversation_log._path(slot_history_key(slot))
    await asyncio.to_thread(path.unlink, missing_ok=True)


async def _archived(home, slot: Any) -> None:  # noqa: F811
    async with _dashboard(home) as client:
        answer = await client.delete(f"/api/chat/slots/{slot.key}")
        assert answer.status == 200, await answer.text()


async def _changed_elsewhere(home, slot: Any) -> None:  # noqa: F811
    other = ConversationLog(home.state.conversation_log._dir)
    fields = {"title": "Theirs", "model": "theirs", "pinned": True}
    await asyncio.to_thread(other.update_metadata, slot_history_key(slot), fields)


Start = Callable[[Any, str], Awaitable[Any]]
Since = Callable[[Any, Any], Awaitable[None]]
STARTS: list[Start] = [_new_chat, _changed_once, _with_a_message, _from_history]
SINCE: dict[Since, tuple[int, str]] = {
    _nothing: SAVED,
    _deleted_elsewhere: READ_ONLY,
    _archived: NOT_FOUND,
    _changed_elsewhere: SAVED,
}
CELLS = [
    (_never_saved, _nothing, READ_ONLY),
    (_never_saved, _deleted_elsewhere, READ_ONLY),
    (_never_saved, _archived, NOT_FOUND),
    *((start, since, answer) for start in STARTS for since, answer in SINCE.items()),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("field", CHANGES)
@pytest.mark.parametrize(
    ("start", "since", "answer"),
    CELLS,
    ids=[f"{start.__name__[1:]}-{since.__name__[1:]}" for start, since, _answer in CELLS],
)
async def test_a_change_needs_the_file(home, start, since, answer, field) -> None:  # noqa: F811
    slot = await start(home, field)
    await since(home, slot)
    held = (slot.title, slot._titled, slot._title_origin, slot.model, slot._dirty)
    before = _files(home)
    status, body = await _patch(home, {field: CHANGES[field]}, _id(slot))
    assert (status, "" if status == 200 else body["error"]["code"]) == answer
    if answer != SAVED:
        now = (slot.title, slot._titled, slot._title_origin, slot.model, slot._dirty)
        assert (now, _files(home)) == (held, before)
        if since is _deleted_elsewhere or start is _never_saved:
            # A restart has nothing to bring back.
            assert _after_restart(home, slot.key) is None
        return
    line = home.state.conversation_log.get_metadata(slot_history_key(slot))
    assert line[HELD[field]] == CHANGES[field]
    if since is _changed_elsewhere:
        assert line["pinned"] is True
    restored = _after_restart(home, slot.key)
    assert restored is not None
    assert getattr(restored, HELD[field]) == CHANGES[field]


@pytest.mark.asyncio
@pytest.mark.parametrize("field", CHANGES)
async def test_a_refusal_says_both_reasons_and_the_next_step(home, field) -> None:  # noqa: F811
    slot = await _never_saved(home, field)
    _status, body = await _patch(home, {field: CHANGES[field]}, _id(slot))
    text = body["error"]["message"]
    assert "never saved" in text and "deleted" in text and "message first" in text
    # That step works.
    slot.append("user", "hello")
    assert await asyncio.to_thread(_save_slot_to_history, home.state, slot)
    status, body = await _patch(home, {field: CHANGES[field]}, _id(slot))
    assert status == 200, body


@pytest.mark.asyncio
@pytest.mark.parametrize("field", CHANGES)
async def test_a_new_chat_deleted_right_before_the_write_stays_deleted(
    home, monkeypatch, field  # noqa: F811
) -> None:
    """The look finds the file and the write does not: the write looks again, in its lock."""
    slot = await _new_chat(home, field)
    held = (slot.title, slot._titled, slot.model)
    path = home.state.conversation_log._path(slot_history_key(slot))
    write = ConversationLog.update_metadata_if
    found: list[bool] = []

    def _write(self: ConversationLog, *args: Any, **kwargs: Any) -> bool:
        found.append(path.exists())
        path.unlink(missing_ok=True)
        return write(self, *args, **kwargs)

    monkeypatch.setattr(ConversationLog, "update_metadata_if", _write)
    status, body = await _patch(home, {field: CHANGES[field]}, _id(slot))
    assert (status, body["error"]["code"]) == READ_ONLY
    assert found[0] is True
    assert ((slot.title, slot._titled, slot.model), path.exists()) == (held, False)
