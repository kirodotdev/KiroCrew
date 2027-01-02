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
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import snapshot_helpers
from test_snapshot import _make_snapshot, _setup_fake_kirocrew

import kiro_crew.dashboard.chat_runner as cr
from kiro_crew import portability
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.dashboard.state_parts.chat_slot import _ChatSlot
from kiro_crew.messaging import privacy_mode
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


@pytest.mark.parametrize(
    ("mode", "pending", "linked_key", "channel_origin", "marked_key", "expected"),
    [
        pytest.param("incognito", None, "", False, "", True, id="incognito-tab"),
        # A background save committed the stricter mode; the loop has not copied
        # it onto the tab yet.
        pytest.param("persistent", "temporary", "", False, "", True, id="pending-temporary"),
        pytest.param("persistent", None, "slack:C1:1.5", True, "", True, id="private-thread"),
        # A legacy Slack tab links the thread's bare timestamp; the thread's mode is
        # kept under its ``slack:`` key.
        pytest.param(
            "persistent", None, "1700000000.000100", True, "", True, id="legacy-slack-link"
        ),
        pytest.param("persistent", None, "", True, "", True, id="unlinked-channel-tab"),
        # A channel command set the mode under the tab's own ``dashboard:`` key, which
        # the turn ran under, and the tab has not taken it on yet.
        pytest.param(
            "persistent", None, "", False, "dashboard:tab", True, id="channel-marked-session"
        ),
        pytest.param("persistent", None, "slack:C2:2.5", True, "", None, id="persistent-thread"),
        pytest.param("persistent", None, "", False, "", None, id="dashboard-tab"),
    ],
)
def test_a_dead_turn_note_is_judged_by_the_tab_it_names_even_once_it_is_gone(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    pending: str | None,
    linked_key: str,
    channel_origin: bool,
    marked_key: str,
    expected: bool | None,
) -> None:
    # A close takes the tab out of the registry, and resettles its restricted key,
    # before the turn's last note rings: the producer judges the tab it still holds.
    monkeypatch.setattr(privacy_mode, "_incognito", type(privacy_mode._incognito)())
    if marked_key:
        privacy_mode.mark_incognito(marked_key)
    state = DashboardState(
        sessions=MagicMock(count=0), crons=MagicMock(), lessons=MagicMock(), start_time=0.0
    )
    state._restricted_keys.update({"slack:C1:1.5", "slack:1700000000.000100"})
    tab = _ChatSlot("slack_C1_1_5", memory_mode=mode)
    tab._pending_memory_mode = pending
    tab.linked_session_key = linked_key
    tab.channel_origin = channel_origin
    turn = SimpleNamespace(slot=tab, state=state, session_key=linked_key or "dashboard:tab")

    cr._notify_turn_died(turn, "chat_stopped_step_limit")

    stored = json.loads((home / "notifications.jsonl").read_text())
    assert stored["slot"] == tab.key
    assert stored.get("restricted") is expected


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
