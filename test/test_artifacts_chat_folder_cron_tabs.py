"""``GET /api/artifacts?chat_folder=<id>`` must list what a scheduled job's tab filed there made.

A cron job's tab is filed into a chat folder by ``chat_folder_id`` (or by hand).
Its slot is named ``cron-<id>`` but its turns run on the linked session
``cron:<id>``, so every artifact the job's agent saves carries ``cron:<id>`` as
its origin, and its transcript is stored under the stem ``cron_<id>``. The
folder scope resolves the folder's sessions through
``live_slot_names_in_folders`` and ``archived_session_names_in_folders``
(``dashboard/chat_folders_records.py``) and compares them with that origin.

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


class _Log:
    def __init__(self, sessions: list[dict[str, Any]]) -> None:
        self._sessions = sessions

    def list_sessions(self) -> list[dict[str, Any]]:
        return [dict(s) for s in self._sessions]

    list_sessions_indexed = list_sessions


def _slot(name: str, folder_id: str, linked: str = "") -> SimpleNamespace:
    return SimpleNamespace(key=name, folder_id=folder_id, linked_session_key=linked)


def _state() -> SimpleNamespace:
    slots = {
        # An open dashboard chat in the folder: the control that works today.
        "chat-1": _slot("chat-1", "reports"),
        # The open tab of job ab12cd34, filed in the folder; its turns run on cron:ab12cd34.
        "cron-ab12cd34": _slot("cron-ab12cd34", "reports", "cron:ab12cd34"),
        # Another job's open tab, filed elsewhere.
        "cron-99999999": _slot("cron-99999999", "other", "cron:99999999"),
    }
    archived = [
        # The closed tab of job ef56ab78, filed in the folder (its stem, as list_sessions names it).
        {"key": "cron_ef56ab78", "folder_id": "reports"},
        # A closed per-run tab of job ab12cd34 (cron:ab12cd34:0a1b2c3d), filed in the folder.
        {"key": "cron_ab12cd34_0a1b2c3d", "folder_id": "reports"},
    ]
    return SimpleNamespace(
        _folders=[
            {"id": "reports", "name": "Reports", "parent_id": ""},
            {"id": "other", "name": "Other", "parent_id": ""},
        ],
        _slots=slots,
        conversation_log=_Log(archived),
        get_slot=lambda _name: None,
    )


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
    s.create(
        name="open-tab-report", slug="open-tab-report", content="x", session_key="cron:ab12cd34"
    )
    s.create(
        name="closed-tab-report", slug="closed-tab-report", content="x", session_key="cron:ef56ab78"
    )
    s.create(name="run-tab-read", slug="run-tab-read", content="x")
    s.record_impression("run-tab-read", by="agent", session_id="cron:ab12cd34:0a1b2c3d")
    s.create(name="other-job", slug="other-job", content="x", session_key="cron:99999999")
    return s


@pytest.mark.asyncio
async def test_folder_scope_lists_the_artifacts_its_cron_tabs_made(store) -> None:
    resp = await api_artifacts_list(_request(_state(), {"chat_folder": "reports"}))
    slugs = {a["slug"] for a in json.loads(resp.body)["artifacts"]}
    assert "chat-made" in slugs  # the ordinary chat in the folder
    assert "other-job" not in slugs  # a job filed in another folder stays out
    expected = {"open-tab-report", "closed-tab-report", "run-tab-read"}
    missing = expected - slugs
    assert (
        missing == set()
    ), f"{len(missing)} of {len(expected)} cron-tab artifacts missing: {sorted(missing)}"


@pytest.mark.asyncio
async def test_other_folder_gets_only_its_own_job(store) -> None:
    resp = await api_artifacts_list(_request(_state(), {"chat_folder": "other"}))
    slugs = {a["slug"] for a in json.loads(resp.body)["artifacts"]}
    assert slugs == {"other-job"}
