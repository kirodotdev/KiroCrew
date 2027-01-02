"""What Crew calls a session (``session_names``): the label a harness is given at a start,
and the running session told of each title stored for its chat.
"""

from __future__ import annotations

import gc
import json
import weakref

import pytest
from redaction_structured_cases import github_classic
from test_cleared_project_not_resurrected import _make_state

from kiro_crew import session_names
from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
from kiro_crew.history import ConversationLog
from kiro_crew.spawn_label import SPAWN_LABEL_MAX_CHARS
from kiro_crew.subagent import SubagentInfo
from kiro_crew.subagent_parts.run_record import seed_run_folder
from kiro_crew.subagent_persistence import create_agent_folder

_TASK = "Review the diff of the billing change and list each defect you can prove from the code"


@pytest.mark.parametrize(
    ("key", "title", "run_label", "expected"),
    [
        ("dashboard:chat-7", "Fix the login bug", "", "Fix the login bug"),
        ("dashboard:chat-7", "", "", "chat-7"),
        ("subagent:run1", "", "Review billing", "Review billing"),
        ("subagent:run1", "", "", _TASK[:SPAWN_LABEL_MAX_CHARS].rstrip()),
        # A run's chat the operator titled.
        ("subagent:run1", "Billing review", "Review billing", "Billing review"),
        ("cron:nightly", "", "", "cron:nightly"),
        # A channel key can hold a phone number, so it names nothing.
        ("whatsapp:15550100", "", "", ""),
        ("dashboard:whatsapp_15550100", "", "", ""),
        ("whatsapp:15550100", "Trip plans", "", "Trip plans"),
        ("", "", "", ""),
    ],
)
def test_the_label_is_the_first_name_crew_has_for_the_session(key, title, run_label, expected):
    if title:
        ConversationLog().set_title(key, title)
    if key == "subagent:run1":
        create_agent_folder("run1", task=_TASK, label=run_label)

    assert session_names.session_label(key) == expected


def test_a_runs_record_carries_the_label_its_caller_gave_it():
    seeded: dict[str, object] = {}
    info = SubagentInfo(id="run1", task=_TASK, label="Review billing")

    seed_run_folder(info, lambda run_id, **fields: seeded.update(fields), lambda outcome: None)

    assert seeded["label"] == "Review billing"


def test_the_label_is_one_short_redacted_line():
    secret = github_classic(seed=1)
    ConversationLog().set_title("dashboard:chat-7", f"Use {secret}\nto " + "x" * 200)

    label = session_names.session_label("dashboard:chat-7")

    assert secret not in label and "\n" not in label
    assert len(label) <= SPAWN_LABEL_MAX_CHARS


@pytest.mark.parametrize("raises", [True, False], ids=["raises", "reports-it"])
def test_a_store_that_cannot_be_read_yields_no_label(monkeypatch, raises):
    def _fail(self, key):
        if raises:
            raise OSError("unreadable")
        return {}, False

    monkeypatch.setattr(ConversationLog, "get_metadata_status", _fail)
    assert session_names.session_label("dashboard:chat-7") is None


class _Session:
    """A running session that keeps the title it finds stored each time it is told to look."""

    def __init__(self, key: str, log: ConversationLog | None = None) -> None:
        self._session_key: str | None = key
        self._log = log or ConversationLog()
        self.read: list[str] = []
        session_names.follow_titles(self)

    def crew_title_stored(self) -> None:
        self.read.append(self._log.get_metadata(self._session_key or "").get("title") or "")


def test_a_stored_title_is_told_to_the_running_sessions_of_that_chat():
    mine, other = _Session("dashboard:chat-7"), _Session("dashboard:chat-8")
    log = ConversationLog()

    log.set_title("dashboard:chat-7", "Fix the login bug")
    log.update_metadata("dashboard:chat-7", {"folder_id": "f1"})  # no title in this write
    assert (
        log.update_metadata_if("dashboard:chat-7", {"title": "Refused"}, lambda m: False) is False
    )
    assert log.update_metadata_if("dashboard:chat-7", {"title": "Billing"}, lambda m: True) is True

    assert mine.read == ["Fix the login bug", "Billing"]
    assert other.read == []


def test_a_title_that_was_not_stored_is_not_read():
    """A transcript that starts with a message keeps that line, so it takes no title."""
    session = _Session("dashboard:chat-7")
    log = ConversationLog()
    path = log._path("dashboard:chat-7")
    path.parent.mkdir(parents=True, exist_ok=True)
    row = json.dumps({"role": "user", "content": "hello"}) + "\n"
    path.write_text(row, encoding="utf-8")

    log.set_title("dashboard:chat-7", "Fix the login bug")
    assert log.update_metadata_if("dashboard:chat-7", {"title": "Billing"}, lambda m: True) is True

    assert path.read_text(encoding="utf-8") == row
    assert set(session.read) == {""}


def test_a_session_is_told_of_the_chat_that_holds_it_now():
    """A pooled session is handed to a chat after it started."""
    session = _Session("")
    session._session_key = "dashboard:chat-7"

    ConversationLog().set_title("dashboard:chat-7", "Fix the login bug")

    assert session.read == ["Fix the login bug"]


@pytest.mark.parametrize("linked", ["", "subagent:run1"])
def test_a_saved_chat_tells_its_session_its_title(tmp_path, linked):
    """A title set on the open chat alone reaches disk with the chat's next save."""
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1", linked_session_key=linked)
    slot.append("user", "hello", "msg msg-u")
    session = _Session(linked or "dashboard:s1", state.conversation_log)

    assert _save_slot_to_history(state, slot, force=True)
    assert set(session.read) == {""}
    slot.title = "Fix the login bug"
    assert _save_slot_to_history(state, slot, force=True)

    assert session.read[-1:] == ["Fix the login bug"]


def test_a_session_that_cannot_take_its_name_does_not_fail_the_write():
    class _Broken(_Session):
        def crew_title_stored(self) -> None:
            raise RuntimeError("no loop")

    broken = _Broken("dashboard:chat-7")

    ConversationLog().set_title("dashboard:chat-7", "Fix the login bug")

    assert ConversationLog().get_metadata("dashboard:chat-7")["title"] == "Fix the login bug"
    assert broken.read == []


def test_a_session_that_ended_is_forgotten():
    session = _Session("dashboard:chat-7")
    assert session in session_names._FOLLOWERS
    ended = weakref.ref(session)
    del session
    gc.collect()
    # Read by identity: a session of another test can live on under the same key.
    assert ended() is None
