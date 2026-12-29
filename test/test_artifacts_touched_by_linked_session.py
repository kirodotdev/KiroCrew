"""``GET /api/artifacts?touched_by=<slot>`` for a tab whose turns run on a linked session.

A scheduled job's tab is the slot ``cron-<id>``, but its turns run on the linked
session ``cron:<id>``, which is the key an artifact its agent saves or reads
records. The tab's "This session" view scopes to both names, and an ordinary
chat's view is unchanged.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import artifacts as art_mod
from kiro_crew.artifacts import ArtifactStore
from kiro_crew.dashboard.handlers.artifacts import api_artifacts_list


def _request(state: Any, query: dict[str, str]) -> MagicMock:
    req = MagicMock()
    req.headers = {"X-Session-Key": "dashboard:test"}
    req.match_info = {}
    req.query = query
    req.read = AsyncMock(return_value=b"")
    req.app = {"state": state}
    return req


def _slugs(resp) -> set[str]:
    return {a["slug"] for a in json.loads(resp.body)["artifacts"]}


@pytest.fixture
def store(tmp_path: Path, monkeypatch) -> ArtifactStore:
    """``job-report`` saved and ``job-read`` read by ``cron:job1``; one artifact per chat."""
    s = ArtifactStore(root=tmp_path / "artifacts")
    monkeypatch.setattr(art_mod, "_default_store", s)
    s.create(name="job-report", slug="job-report", content="x", session_key="cron:job1")
    s.create(name="job-read", slug="job-read", content="x")
    s.record_impression("job-read", by="agent", session_id="cron:job1")
    s.create(name="chat-made", slug="chat-made", content="x", session_key="chat-1")
    s.create(name="other-chat", slug="other-chat", content="x", session_key="chat-2")
    return s


@pytest.fixture
def state() -> SimpleNamespace:
    """Open slots: the job's tab ``cron-job1`` linked to ``cron:job1``, and chat ``chat-1``."""
    slots = {
        "cron-job1": SimpleNamespace(linked_session_key="cron:job1", display_title="Daily report"),
        "chat-1": SimpleNamespace(linked_session_key="", display_title="Chat"),
    }
    return SimpleNamespace(get_slot=slots.get)


@pytest.mark.asyncio
async def test_job_tab_lists_what_its_linked_session_saved_or_read(store, state) -> None:
    resp = await api_artifacts_list(_request(state, {"touched_by": "cron-job1"}))
    assert _slugs(resp) == {"job-report", "job-read"}


@pytest.mark.asyncio
async def test_ordinary_chat_lists_only_its_own(store, state) -> None:
    resp = await api_artifacts_list(_request(state, {"touched_by": "chat-1"}))
    assert _slugs(resp) == {"chat-made"}
