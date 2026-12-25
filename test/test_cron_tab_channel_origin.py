"""A cron job's tab is never a channel's tab, after a restart or a History reopen.

The tab ``cron-<id>`` is linked to its job's own ``cron:<id>`` transcript. The open-tab
restore (``metadata_codec.slot_args``) and the History reopen (``chat_api/resume.py``)
both read the link back from the transcript's line, and neither may mark the tab
``channel_origin``: ``GET /v1/crew/chats`` leaves channel tabs out, so the job's chat
would drop off the app's list after a restart. ``channel_origin`` is a
once-flag every save keeps, so a line can already carry it from such a read; the tab
still comes back as a job's tab, and the flag stays on disk unread.

What else reads the flag on a job's tab, and the answer each gives:

* the chat list and the transcript an agent switch writes to change with it;
* merge-back into the tab and an agent renaming the tab are refused by checks that do
  not read the flag, whatever it says, and are pinned here.

A real channel's tab still restores as channel-origin and stays off the list, and so
does an app's session.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_app_with_agent_routes, _make_state

from kiro_crew.dashboard import crew_api_chat_rows
from kiro_crew.dashboard.chat_merge_back import _parent_not_dashboard_refusal
from kiro_crew.dashboard.chat_persistence import (
    _rehydrate_slot_from_history,
    rehydrate_slot_from_history_async,
)
from kiro_crew.dashboard.chat_utils_slots import effective_session_key, slot_history_key
from kiro_crew.dashboard.session_control_parts.target_authorization import _live_target_refusal
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.history import _safe_key

JOB_ID = "0a1b2c3d"
KEY = f"cron:{JOB_ID}"
TAB = f"cron-{JOB_ID}"
CHANNEL_KEY = "slack:1700000000.123456"


def _write_line(tmp_path: Any, history_key: str, **meta: Any) -> None:
    lines = [
        json.dumps({"_type": "metadata", "created_at": "2026-11-01T00:00:00", **meta}),
        json.dumps({"role": "user", "content": "run", "ts": "2026-11-01T00:00:01+00:00"}),
        json.dumps({"role": "assistant", "content": "done", "ts": "2026-11-01T00:00:02+00:00"}),
    ]
    path = tmp_path / f"{_safe_key(history_key)}.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _line(tmp_path: Any, history_key: str) -> dict[str, Any]:
    path = tmp_path / f"{_safe_key(history_key)}.jsonl"
    return json.loads(path.read_text(encoding="utf-8").splitlines()[0])


@pytest.fixture()
def state(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    st = _make_state(tmp_path)
    st.push_slots_update = lambda: None  # type: ignore[method-assign]
    monkeypatch.setattr("kiro_crew.history._sessions_dir", lambda: tmp_path)
    return st


def _restored(state: Any, tmp_path: Any, **meta: Any) -> _ChatSlot:
    """The job's tab as a gateway start restores it from its open line."""
    _write_line(tmp_path, KEY, linked_session_key=KEY, origin="cron", **meta)
    slot = _rehydrate_slot_from_history(state, TAB)
    assert slot is not None and slot.linked_session_key == KEY
    return slot


async def _reopened(state: Any, tmp_path: Any, **meta: Any) -> _ChatSlot:
    """The job's closed tab as the History tab reopens it."""
    # ``closed_at`` set well in the past: without it the reopen's compare-and-clear
    # reads the file's mtime, which a coarse Windows clock can put at or past the
    # moment the reopen started, and the clear is then skipped.
    _write_line(
        tmp_path,
        KEY,
        linked_session_key=KEY,
        origin="cron",
        closed=True,
        closed_id="c1",
        closed_at=1_700_000_000.0,
        **meta,
    )
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post(f"/api/chat/slots/{TAB}/resume", json={"key": KEY})
        assert resp.status == 200
    slot = state.get_slot(TAB)
    assert slot is not None and slot.linked_session_key == KEY
    return slot


async def _job_tab(how: str, state: Any, tmp_path: Any, **meta: Any) -> _ChatSlot:
    if how == "restart":
        # The async restore, as a gateway start drives it: it waits for the tab_id
        # backfill to finish before it returns, so no worker still holds the transcript.
        _write_line(tmp_path, KEY, linked_session_key=KEY, origin="cron", **meta)
        slot = await rehydrate_slot_from_history_async(state, TAB)
        assert slot is not None and slot.linked_session_key == KEY
        return slot
    return await _reopened(state, tmp_path, **meta)


HOW = pytest.mark.parametrize("how", ["restart", "history-reopen"])
# A line no read has marked yet, and one a wrong earlier read already marked.
LINES = pytest.mark.parametrize("meta", [{}, {"channel_origin": True}], ids=["clean", "marked"])


def _list_row(slot: _ChatSlot) -> dict[str, Any]:
    """The fields of the sidebar row ``crew_api_chat_rows.listed`` reads."""
    return {
        "key": slot.key,
        "history_key": slot_history_key(slot),
        "memory_mode": slot.memory_mode,
        "app": getattr(slot, "_app", "") or "",
    }


def _listed(slot: _ChatSlot) -> bool:
    return crew_api_chat_rows.listed(_list_row(slot), slot, lambda _p: True, shared=False)


@HOW
@LINES
@pytest.mark.asyncio
async def test_a_job_tab_is_not_channel_origin(how, meta, state, tmp_path) -> None:
    slot = await _job_tab(how, state, tmp_path, **meta)

    assert slot.channel_origin is False


@HOW
@LINES
@pytest.mark.asyncio
async def test_a_job_tab_stays_in_the_chat_list(how, meta, state, tmp_path) -> None:
    slot = await _job_tab(how, state, tmp_path, **meta)

    assert _listed(slot) is True


def test_a_marked_line_keeps_its_flag_on_disk_and_is_not_read(state, tmp_path) -> None:
    from kiro_crew.dashboard.chat_persistence import _save_slot_to_history

    # Synchronous, as the gateway's save thread is: with no running loop the restore's
    # tab_id backfill lands before the save, and the save's rename keeps its Windows
    # retry. On a loop thread the backfill reads this file from a worker while the
    # save's one rename attempt fails with ``[WinError 5]``.
    slot = _restored(state, tmp_path, channel_origin=True)
    slot.append("user", "a later turn")
    slot.drain()
    _save_slot_to_history(state, slot, closed=False)

    # The once-flag is carried as it was; the next restore reads past it again.
    assert _line(tmp_path, KEY).get("channel_origin") is True
    del state._slots[TAB]
    assert _rehydrate_slot_from_history(state, TAB).channel_origin is False


@HOW
@pytest.mark.asyncio
async def test_an_agent_switch_writes_the_tabs_own_dashboard_transcript(
    how, state, tmp_path, monkeypatch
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
    slot = await _job_tab(how, state, tmp_path, channel_origin=True)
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

    # A linked cron tab keeps its agent in its own ``dashboard:`` transcript, as it
    # does before any restart; the job's ``cron:`` transcript is not the tab's.
    assert written and set(written) == {f"dashboard:{TAB}"}


@HOW
@pytest.mark.asyncio
async def test_merge_back_into_a_job_tab_is_still_refused(how, state, tmp_path) -> None:
    """Refused on main too: a fork of the tab names the ``cron:`` session, not a dashboard one."""
    parent = await _job_tab(how, state, tmp_path)
    fork = _ChatSlot("fork-of-cron")
    fork.forked_from = effective_session_key(parent)
    state.sessions.mirror_accepts_inbound = MagicMock(return_value=False)

    refusal = _parent_not_dashboard_refusal(state, fork, parent)

    assert refusal is not None and refusal.status == 409
    assert json.loads(refusal.body)["code"] == "parent_not_dashboard"


@HOW
@pytest.mark.asyncio
async def test_an_agent_renaming_a_job_tab_is_still_refused(how, state, tmp_path) -> None:
    """Refused on main too: the self-rename's first check refuses a scheduled run's tab."""
    slot = await _job_tab(how, state, tmp_path)

    refusal = _live_target_refusal(slot, allow_ephemeral=True)

    assert refusal is not None and refusal[1] == "unattended_target"


def test_a_channel_tab_still_restores_as_channel_origin_and_stays_off_the_list(
    state, tmp_path
) -> None:
    name = "slack_1700000000.123456"
    _write_line(tmp_path, CHANNEL_KEY, linked_session_key=CHANNEL_KEY, channel_origin=True)

    slot = _rehydrate_slot_from_history(state, name)

    assert slot is not None and slot.channel_origin is True
    assert _listed(slot) is False


def test_an_apps_job_tab_stays_off_the_list(state, tmp_path) -> None:
    slot = _restored(state, tmp_path, app="app-1")

    assert slot._app == "app-1" and slot.channel_origin is False
    assert _listed(slot) is False
