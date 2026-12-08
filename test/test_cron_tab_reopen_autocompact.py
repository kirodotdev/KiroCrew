"""A cron tab closed with its own auto-compact threshold gets it back when it reopens.

The threshold is set through the real ``POST /api/chat/slots/{slot}/autocompact``
route and saved through the real save path. The tab is then closed (dropped from
the slot table, as a close does) and the job's next run re-mints it through
``ensure_cron_slot``. The reopened tab must report, keep on disk and apply the
threshold it was closed with, as it already does for its turn time limit, colour
and pin.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.chat import api_chat_slot_autocompact
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.session import SessionManager

_PCT = 60.0


def _manager() -> SessionManager:
    return SessionManager(KiroCrewConfig(), provider_factory=lambda *a, **k: object())


def _override_of(mgr: SessionManager, key: str) -> float | None:
    return mgr._compaction.state.pct_overrides.get(mgr._fold_key(key))


def _state(tmp_path, monkeypatch) -> DashboardState:
    from kiro_crew.history import ConversationLog

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    return DashboardState(
        sessions=_manager(),
        crons=MagicMock(list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})),
        lessons=MagicMock(load_all=MagicMock(return_value=[])),
        start_time=0.0,
        conversation_log=ConversationLog(base_dir=tmp_path),
    )


def _app(state: DashboardState) -> web.Application:
    app = web.Application()
    app["state"] = state
    app.router.add_get("/api/chat/slots/{slot}/autocompact", api_chat_slot_autocompact)
    app.router.add_post("/api/chat/slots/{slot}/autocompact", api_chat_slot_autocompact)
    return app


def _job() -> MagicMock:
    job = MagicMock()
    job.id = "j1"
    job.name = "nightly"
    job.agent_id = ""
    job.member_id = ""
    job.memory_store = ""
    job.persistent_session = True
    job.hide_in_chat = False
    return job


async def _closed_tab_with_threshold(state: DashboardState) -> None:
    """A cron tab with one run's reply, given its own threshold, then closed."""
    from kiro_crew.dashboard.chat_persistence import _save_slot_to_history

    slot = state.get_or_create_slot("cron-j1")
    slot.linked_session_key = "cron:j1"
    slot.append("assistant", "run one", "")
    assert await asyncio.to_thread(_save_slot_to_history, state, slot, force=True)
    async with TestClient(TestServer(_app(state))) as client:
        resp = await client.post("/api/chat/slots/cron-j1/autocompact", json={"pct": _PCT})
        assert resp.status == 200, await resp.text()
        assert (await resp.json())["pct"] == _PCT
    log = state.conversation_log
    assert log is not None
    assert log.get_metadata("cron:j1")["autocompact_pct"] == _PCT
    state._slots.pop("cron-j1")


async def _get_pct(state: DashboardState) -> float | None:
    async with TestClient(TestServer(_app(state))) as client:
        resp = await client.get("/api/chat/slots/cron-j1/autocompact")
        assert resp.status == 200, await resp.text()
        return (await resp.json())["pct"]


@pytest.mark.asyncio
async def test_reopened_cron_tab_reports_and_keeps_its_threshold(tmp_path, monkeypatch) -> None:
    from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
    from kiro_crew.dashboard.cron_inject import ensure_cron_slot

    state = _state(tmp_path, monkeypatch)
    await _closed_tab_with_threshold(state)

    await ensure_cron_slot(state, _job())  # the job's next run reopens the tab
    slot = state.get_slot("cron-j1")
    assert slot is not None and slot.linked_session_key == "cron:j1"

    # The session menu's popover reads the threshold through the route.
    assert await _get_pct(state) == _PCT

    # The run's reply is saved; the stored threshold must survive that save.
    slot.append("assistant", "run two", "")
    assert await asyncio.to_thread(_save_slot_to_history, state, slot, force=True)
    log = state.conversation_log
    assert log is not None
    assert log.get_metadata("cron:j1").get("autocompact_pct") == _PCT


@pytest.mark.asyncio
async def test_reopened_cron_tab_after_restart_compacts_at_its_threshold(
    tmp_path, monkeypatch
) -> None:
    from kiro_crew.dashboard.cron_inject import ensure_cron_slot

    await _closed_tab_with_threshold(_state(tmp_path, monkeypatch))

    # Gateway restart: a new process, a new SessionManager with an empty override map.
    restarted = _state(tmp_path, monkeypatch)
    await ensure_cron_slot(restarted, _job())
    slot = restarted.get_slot("cron-j1")
    assert slot is not None and slot.linked_session_key == "cron:j1"

    # The run's session compacts at the tab's threshold, not the global one.
    assert _override_of(restarted.sessions, "cron:j1") == _PCT
    assert slot.autocompact_pct == _PCT
