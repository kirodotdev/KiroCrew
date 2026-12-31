"""A session document's ``updated_at`` names its instant with a UTC offset.

The page parses it with ``Date.parse``, which reads a stamp with no offset in
the browser's zone, so a naive gateway-local stamp shows hours off elsewhere.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from body_stream_helpers import attach_json_body

from kiro_crew import artifacts as art_mod
from kiro_crew.artifacts import ArtifactStore
from kiro_crew.dashboard.handlers import artifacts as h

_MODIFIED = 1_765_900_000.25  # 2025-12-16T15:46:40.25Z


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ArtifactStore:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    s = ArtifactStore(root=tmp_path / "artifacts")
    monkeypatch.setattr(art_mod, "_default_store", s)
    return s


@pytest.fixture(autouse=True)
def _quiet(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(h, "_is_restricted_session", lambda state, request: False)
    _floor_monkeypatch.setattr(h, "_audit", lambda **kw: None)


class _Log:
    def __init__(self, sessions: list[dict], messages: dict[str, list[dict]]) -> None:
        self._sessions, self._messages = sessions, messages

    def list_sessions_indexed(self) -> list[dict]:
        return self._sessions

    def read_messages(self, key: str) -> list[dict]:
        return self._messages.get(key, [])


def _req(log: Any) -> MagicMock:
    req = MagicMock()
    req.headers = {"X-Session-Key": "dashboard:test"}
    req.match_info = {}
    req.query = {}
    req.rel_url.query = {}
    attach_json_body(req, b"")
    state = MagicMock()
    state.conversation_log = log
    req.app = {"state": state}
    return req


def _change(path: str) -> dict:
    return {"ts": "2025-12-16T15:46:40+00:00", "meta": {"file_changes": [{"path": path}]}}


@pytest.mark.asyncio
async def test_updated_at_carries_an_offset_and_the_session_instant(
    store: ArtifactStore, tmp_path: Path
) -> None:
    doc = str(tmp_path / "plan.md")
    log = _Log([{"key": "chat-1", "title": "T", "modified": _MODIFIED}], {"chat-1": [_change(doc)]})
    resp = await h.api_artifact_session_docs(_req(log))
    (entry,) = json.loads(resp.body)["docs"]
    stamp = datetime.fromisoformat(entry["updated_at"])
    # A reader in any zone must get the same instant from the string alone.
    assert stamp.utcoffset() is not None, entry["updated_at"]
    assert stamp.timestamp() == _MODIFIED
    assert stamp.astimezone(timezone.utc).isoformat() == "2025-12-16T15:46:40.250000+00:00"


@pytest.mark.asyncio
async def test_unknown_modified_stays_empty(store: ArtifactStore, tmp_path: Path) -> None:
    """Left alone: a session with no usable ``modified`` still has no date."""
    doc = str(tmp_path / "plan.md")
    log = _Log([{"key": "chat-1", "title": "T", "modified": "bad"}], {"chat-1": [_change(doc)]})
    resp = await h.api_artifact_session_docs(_req(log))
    assert json.loads(resp.body)["docs"][0]["updated_at"] == ""
