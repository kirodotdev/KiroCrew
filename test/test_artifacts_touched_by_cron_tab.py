"""``GET /api/artifacts?touched_by=<slot>`` for a scheduled job's open tab.

The chat side panel's Artifacts tab lists "This session" through
``?touched_by=<slot>`` (``ActivityViewer.tsx``). A cron job's tab is named
``cron-<id>`` but its turns run on the linked session ``cron:<id>``, so what
its agent saves carries ``cron:<id>`` as its origin. ``_session_touched``
folds only ``dashboard:`` and channel keys (``artifact_store/rules.py``), so
the route adds the open slot's linked session key to the scope.

Counts what the real route returns from a real ``ArtifactStore``.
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


def _slot(name: str, linked: str = "") -> SimpleNamespace:
    return SimpleNamespace(key=name, folder_id="", linked_session_key=linked)


def _state() -> SimpleNamespace:
    slots = {
        "chat-1": _slot("chat-1"),
        "cron-ab12cd34": _slot("cron-ab12cd34", "cron:ab12cd34"),
        "cron-99999999": _slot("cron-99999999", "cron:99999999"),
    }
    return SimpleNamespace(_folders=[], _slots=slots, get_slot=lambda name: slots.get(name))


def _request(state: Any, query: dict[str, str]) -> MagicMock:
    req = MagicMock()
    req.headers = {"X-Session-Key": "dashboard:test"}
    req.match_info = {}
    req.query = query
    req.read = AsyncMock(return_value=b"")
    req.app = {"state": state}
    return req


@pytest.fixture
def store(tmp_path: Path, monkeypatch) -> ArtifactStore:
    s = ArtifactStore(root=tmp_path / "artifacts")
    monkeypatch.setattr(art_mod, "_default_store", s)
    s.create(name="chat-made", slug="chat-made", content="x", session_key="chat-1")
    s.create(name="job-report", slug="job-report", content="x", session_key="cron:ab12cd34")
    s.create(name="job-read", slug="job-read", content="x")
    s.record_impression("job-read", by="agent", session_id="cron:ab12cd34")
    s.create(name="other-job", slug="other-job", content="x", session_key="cron:99999999")
    return s


async def _slugs(query: dict[str, str]) -> set[str]:
    resp = await api_artifacts_list(_request(_state(), query))
    return {a["slug"] for a in json.loads(resp.body)["artifacts"]}


@pytest.mark.asyncio
async def test_cron_tab_this_session_lists_what_its_job_made(store) -> None:
    slugs = await _slugs({"touched_by": "cron-ab12cd34"})
    assert "other-job" not in slugs
    assert "chat-made" not in slugs
    touched = {"job-report", "job-read"}
    missing = touched - slugs
    assert (
        missing == set()
    ), f"{len(missing)} of {len(touched)} artifacts the cron tab's job touched missing: {sorted(missing)}"


@pytest.mark.asyncio
async def test_ordinary_chat_unchanged(store) -> None:
    assert await _slugs({"touched_by": "chat-1"}) == {"chat-made"}
