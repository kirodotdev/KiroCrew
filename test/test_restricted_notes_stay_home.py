"""Bell notes from Incognito and Temporary chats stay in the bell and never leave the install.

The delivery sink marks a note such a chat published, or one that names such a chat, and
the whole-install export (with or without chats) and the snapshot's ``notifications``
component leave the marked lines out, as they leave out the chat's transcript. Notes from
persistent chats, and lines that do not parse, travel unchanged.
"""

from __future__ import annotations

import io
import json
import tarfile
import zipfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import snapshot_helpers
from test_snapshot import _make_snapshot, _setup_fake_kirocrew

from kiro_crew import portability
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.dashboard.state_parts.chat_slot import _ChatSlot
from kiro_crew.notifications.bus import NotificationPayload

_no_gateway = snapshot_helpers._no_gateway

_MARKED = b'{"ts": "1", "kind": "agent", "title": "From a private chat", "restricted": true}\n'
_PLAIN = b'{"ts": "2", "kind": "agent", "title": "From a persistent chat", "slot": "kept"}\n'
_DAMAGED = b"not a note\n"
_UNDECODABLE = b'{"ts": "4", "title": "\xff"}\n'
_CRLF = b'{"ts": "3", "kind": "cron", "title": "Nightly"}\r\n'
_FILE = _MARKED + _PLAIN + _DAMAGED + _MARKED + _UNDECODABLE + _CRLF
_EXPORTED = _PLAIN + _DAMAGED + _UNDECODABLE + _CRLF


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    mc = tmp_path / "home"
    mc.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(mc))
    return mc


def test_a_note_from_or_about_a_private_chat_is_marked_and_still_in_the_bell(home: Path) -> None:
    state = DashboardState(
        sessions=MagicMock(count=0), crons=MagicMock(), lessons=MagicMock(), start_time=0.0
    )
    for key, mode in (("inc", "incognito"), ("tmp", "temporary"), ("kept", "persistent")):
        state._slots[key] = _ChatSlot(key, memory_mode=mode)
    state._restricted_keys.add("slack:C1:1.5")

    state.notify("agent", "Approval expired", "in the Incognito chat", meta={"slot": "inc"})
    state.notification_bus.push(
        NotificationPayload(
            source="system",
            channel="system.agent",
            title="Summary",
            body="what the Temporary chat found",
            key="summary",
            publisher_session="dashboard:tmp",
        )
    )
    state.notify("agent", "Reply ready", "in the thread", meta={"session_key": "slack:C1:1.5"})
    state.notify("agent", "Done", "persistent", meta={"slot": "kept", "restricted": True})

    stored = [json.loads(line) for line in (home / "notifications.jsonl").read_text().splitlines()]
    titles = ["Approval expired", "Summary", "Reply ready", "Done"]
    assert [row["title"] for row in stored] == titles
    assert [row.get("restricted") for row in stored] == [True, True, True, None]
    assert [note["title"] for note in state._notification_log] == titles


@pytest.mark.parametrize("include_sessions", [False, True])
def test_an_export_leaves_marked_notes_out(home: Path, include_sessions: bool) -> None:
    (home / "notifications.jsonl").write_bytes(_FILE)

    data, _manifest = portability.create_export_zip(include_sessions=include_sessions)

    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        (member,) = [n for n in zf.namelist() if n.endswith("/notifications.jsonl")]
        assert zf.read(member) == _EXPORTED
    assert (home / "notifications.jsonl").read_bytes() == _FILE


def test_a_snapshot_leaves_marked_notes_out(home: Path, tmp_path: Path) -> None:
    _setup_fake_kirocrew(home)
    (home / "notifications.jsonl").write_bytes(_FILE)
    out = tmp_path / "out"
    out.mkdir()

    tarball = _make_snapshot(home, out, ["--components", "notifications"])

    with tarfile.open(str(tarball)) as tar:
        (member,) = [m for m in tar.getmembers() if m.name.endswith("/notifications.jsonl")]
        extracted = tar.extractfile(member)
        assert extracted is not None
        assert extracted.read() == _EXPORTED
    assert (home / "notifications.jsonl").read_bytes() == _FILE
