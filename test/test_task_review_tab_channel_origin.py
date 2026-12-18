"""A task-review tab reopened from History is not a channel's tab and stays listed.

The tab ``task-review-<token>`` is linked to the ``taskrunner:<task>:chat:<token>``
session minted for it. The History reopen (``chat_api/resume.py``) reads that link back
from the transcript's line, and must not mark the tab ``channel_origin``:
``GET /v1/crew/chats`` leaves channel tabs out, so the review chat would drop off the
list of chats an app and the API read. ``channel_origin`` is a once-flag every save
keeps, so a line can already carry it; the tab still reopens as a task's tab.

A review tab whose line names an app keeps the mark: this reopen takes the slot's app
from the request, so the mark is what keeps that chat off the chat list. A plain chat
is listed unless its line carries the mark, and an agent switch on a reopened review
tab writes the tab's own ``dashboard:`` transcript.

A channel's transcript reopened from History is still channel-origin and stays off
the list.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_app_with_agent_routes, _make_state

from kiro_crew.dashboard import crew_api_chat_rows
from kiro_crew.dashboard.chat_utils_slots import slot_history_key
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.history import _safe_key

TOKEN = "rv1"
KEY = f"taskrunner:T1:chat:{TOKEN}"
TAB = f"task-review-{TOKEN}"
CHANNEL_KEY = "slack:1700000000.123456"
CHANNEL_TAB = "slack_1700000000.123456"


def _write_line(tmp_path: Any, history_key: str, **meta: Any) -> None:
    lines = [
        json.dumps({"_type": "metadata", "created_at": "2026-11-01T00:00:00", **meta}),
        json.dumps({"role": "user", "content": "review", "ts": "2026-11-01T00:00:01+00:00"}),
        json.dumps({"role": "assistant", "content": "done", "ts": "2026-11-01T00:00:02+00:00"}),
    ]
    path = tmp_path / f"{_safe_key(history_key)}.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


@pytest.fixture()
def state(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    st = _make_state(tmp_path)
    st.push_slots_update = lambda: None  # type: ignore[method-assign]
    monkeypatch.setattr("kiro_crew.history._sessions_dir", lambda: tmp_path)
    return st


async def _reopened(state: Any, tmp_path: Any, tab: str, key: str, **meta: Any) -> _ChatSlot:
    """The closed transcript *key* as the History tab reopens it into slot *tab*."""
    # ``closed_at`` set well in the past: without it the reopen's compare-and-clear
    # reads the file's mtime, which a coarse Windows clock can put at or past the
    # moment the reopen started, and the clear is then skipped.
    _write_line(tmp_path, key, closed=True, closed_id="c1", closed_at=1_700_000_000.0, **meta)
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post(f"/api/chat/slots/{tab}/resume", json={"key": key})
        assert resp.status == 200, await resp.text()
    slot = state.get_slot(tab)
    assert slot is not None
    return slot


def _listed(slot: _ChatSlot) -> bool:
    row = {
        "key": slot.key,
        "history_key": slot_history_key(slot),
        "memory_mode": slot.memory_mode,
        "app": getattr(slot, "_app", "") or "",
    }
    return crew_api_chat_rows.listed(row, slot, lambda _p: True, shared=False)


# A line no read has marked yet, and one a wrong earlier read already marked.
LINES = pytest.mark.parametrize("meta", [{}, {"channel_origin": True}], ids=["clean", "marked"])


@LINES
@pytest.mark.asyncio
async def test_a_reopened_task_review_tab_is_not_channel_origin(meta, state, tmp_path) -> None:
    slot = await _reopened(state, tmp_path, TAB, KEY, linked_session_key=KEY, **meta)

    assert slot.linked_session_key == KEY
    assert slot.channel_origin is False


@LINES
@pytest.mark.asyncio
async def test_a_reopened_task_review_tab_stays_in_the_chat_list(meta, state, tmp_path) -> None:
    slot = await _reopened(state, tmp_path, TAB, KEY, linked_session_key=KEY, **meta)

    assert _listed(slot) is True


@pytest.mark.asyncio
async def test_a_reopened_channel_tab_is_still_channel_origin_and_off_the_list(
    state, tmp_path
) -> None:
    slot = await _reopened(
        state, tmp_path, CHANNEL_TAB, CHANNEL_KEY, linked_session_key=CHANNEL_KEY
    )

    assert slot.channel_origin is True
    assert _listed(slot) is False


@LINES
@pytest.mark.asyncio
async def test_an_apps_review_tab_keeps_the_mark_and_stays_off_the_list(
    meta, state, tmp_path
) -> None:
    slot = await _reopened(state, tmp_path, TAB, KEY, linked_session_key=KEY, app="app-1", **meta)

    assert slot.linked_session_key == KEY
    assert slot.channel_origin is True
    assert _listed(slot) is False


@pytest.mark.asyncio
async def test_a_reopened_plain_chat_stays_in_the_chat_list(state, tmp_path) -> None:
    slot = await _reopened(state, tmp_path, "plain1", "dashboard:plain1")

    assert slot.channel_origin is False
    assert _listed(slot) is True


@pytest.mark.asyncio
async def test_a_marked_plain_chat_is_still_channel_origin_and_off_the_list(
    state, tmp_path
) -> None:
    slot = await _reopened(state, tmp_path, "plain1", "dashboard:plain1", channel_origin=True)

    assert slot.channel_origin is True
    assert _listed(slot) is False


@pytest.mark.asyncio
async def test_an_agent_switch_on_a_reopened_review_tab_writes_its_own_dashboard_transcript(
    state, tmp_path, monkeypatch
) -> None:
    # The agent config is not under test: an empty one, and a plain binding for the pick.
    cfg = MagicMock(agents={}, memory_stores={}, default_workspace="default")
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.KiroCrewConfig.load", lambda: cfg)
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_handlers.resolve_agent_bindings",
        lambda *_a, **_k: MagicMock(
            workspace_dir="", memory_store_name="", selection_kind="", requested_resolved=True
        ),
    )
    from kiro_crew.session_agent_selection import SelectionChange

    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_handlers._record_explicit_agent_selection",
        AsyncMock(return_value=SelectionChange(None, None)),
    )
    slot = await _reopened(state, tmp_path, TAB, KEY, linked_session_key=KEY, channel_origin=True)
    state.sessions.reset = AsyncMock(return_value=True)
    written: list[str] = []
    real_update = state.conversation_log.update_metadata
    monkeypatch.setattr(
        state.conversation_log,
        "update_metadata",
        lambda key, *a, **k: written.append(key) or real_update(key, *a, **k),
    )
    async with TestClient(TestServer(_make_app_with_agent_routes(state))) as client:
        resp = await client.post(f"/api/chat/slots/{slot.key}/agent", json={"agent": "writer"})
        assert resp.status == 200, await resp.text()

    # A reopened review tab keeps its agent in its own ``dashboard:`` transcript, as it
    # does before it is closed; the task's ``taskrunner:`` transcript is not the tab's.
    assert written and set(written) == {f"dashboard:{TAB}"}
