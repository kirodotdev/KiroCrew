"""What the bell says about a wake-up whose chat is closed or deleted, and what the row of a
wake-up says of itself."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from chat_test_helpers import _make_state

from kiro_crew.channel_host import bot_inbox, inbox_worker, wake_receiver, wake_rights
from kiro_crew.channel_host.wake_receiver import build, wake_line
from kiro_crew.dashboard.chat_handlers import RESERVED_ROW_META_KEYS
from kiro_crew.notifications.bus import NotificationPayload
from kiro_crew.portable_events.worker import Message, NotNow
from kiro_crew.scheduling import chat_wakes
from kiro_crew.scheduling.chat_wakes import Conversation

CHAT = Conversation("tab-1", "dashboard_tab-1", "2026-12-26T00:00:00")
#: The row's mark, as the dashboard reads it (``sessionRelay.ts``).
WAKE_META_KEY = "wake"
DUE = 1_798_488_000.0  # 20:00 UTC on the last Monday of the year


class _Log:
    """The transcripts of a data home, by the metadata each opens with."""

    def __init__(self, root: Path, found: dict[str, dict[str, Any]]) -> None:
        self.root, self.found = root, found

    def get_metadata_status(self, name: str) -> tuple[dict[str, Any], bool]:
        return self.found.get(name, {}), True

    def _path(self, name: str) -> Path:
        return self.root / f"{name}.jsonl"


class _Bell:
    def __init__(self, log: _Log) -> None:
        self.conversation_log = log
        self.notes: list[dict[str, Any]] = []
        self.stores = True
        self.sessions: Any = None

    def get_slot(self, _key: str) -> None:
        return None

    @property
    def notification_bus(self) -> _Bell:
        return self

    @property
    def last_notification_persist(self) -> Any:
        async def stored() -> bool:
            return self.stores

        return stored()

    def push(self, note: NotificationPayload) -> None:
        self.notes.append(vars(note))


@pytest.fixture
def bell(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Bell:
    from zoneinfo import ZoneInfo

    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    monkeypatch.setattr(
        "kiro_crew.cron_service.schedule.get_local_tz",
        lambda: ("America/Los_Angeles", ZoneInfo("America/Los_Angeles")),
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_persistence._transcripts_may_be_remote_only", lambda: False
    )
    monkeypatch.setattr("kiro_crew.session_storage.trash_root", lambda: tmp_path / "trash")
    log = _Log(tmp_path, {CHAT.history: {"created_at": CHAT.born, "title": "Rent"}})
    (tmp_path / "another-chat.jsonl").write_text("{}\n")
    return _Bell(log)


@pytest.mark.asyncio
async def test_the_note_names_the_chat_the_reminder_and_the_local_time(bell: _Bell) -> None:
    await wake_receiver.WakeNotes().tell(bell, CHAT, "sch_a_1", due=DUE, said="Pay the\nrent")
    (note,) = bell.notes
    assert note["title"] == "Wake-up waiting in “Rent”"
    assert note["body"] == (
        "“Pay the rent” was due 2026-12-28 12:00 PST. It comes when you open the chat."
    )
    assert note["meta"] == {"slot": CHAT.tab, "history_key": "dashboard:tab-1"}
    params = {"due": DUE, "text": "Pay the rent", "chat": "Rent"}
    assert note["i18n"] == {"id": "wake_waits_named", "params": params}


@pytest.mark.asyncio
async def test_a_chat_with_no_title_and_an_event_with_no_own_text(bell: _Bell) -> None:
    bell.conversation_log.found[CHAT.history].pop("title")
    await wake_receiver.WakeNotes().tell(bell, CHAT, "evt_a_1", due=DUE, said="")
    (note,) = bell.notes
    assert note["title"] == "Wake-up waiting in a closed chat"
    assert note["body"] == "It was due 2026-12-28 12:00 PST. It comes when you open the chat."
    assert note["i18n"] == {"id": "wake_waits_event", "params": {"due": DUE}}


@pytest.mark.parametrize(
    "due", [DUE * 1000, 202612282000, 1e300, float("nan"), -1, 10**400, True, "soon", None]
)
def test_a_due_that_is_no_date_reads_as_now_so_the_event_still_comes(due: Any) -> None:
    event = {"id": "evt_1", "data": {"due": due, "text": "hi"}}
    assert chat_wakes.due_of(event, DUE) == DUE
    line = wake_line(Message("d1", "s", event), crew=False, now=DUE)
    assert "due 2026-12-28 20:00:00 UTC]" in line


def test_a_due_in_seconds_is_kept() -> None:
    assert chat_wakes.due_of({"data": {"due": DUE - 60}}, DUE) == DUE - 60


@pytest.mark.asyncio
async def test_a_long_reminder_is_cut(bell: _Bell) -> None:
    await wake_receiver.WakeNotes().tell(bell, CHAT, "sch_a_1", due=DUE, said="word " * 100)
    shown = bell.notes[0]["i18n"]["params"]["text"]
    assert len(shown) <= 121 and shown.endswith("word…")


@pytest.mark.asyncio
async def test_a_restart_repeats_no_note(bell: _Bell) -> None:
    await wake_receiver.WakeNotes().tell(bell, CHAT, "sch_a_1", due=DUE, said="x")
    after = wake_receiver.WakeNotes()
    await after.tell(bell, CHAT, "sch_a_1", due=DUE, said="x")
    assert len(bell.notes) == 1
    await after.tell(bell, CHAT, "sch_b_1", due=DUE, said="y")
    assert len(bell.notes) == 2


@pytest.mark.asyncio
async def test_an_unreadable_file_still_tells(bell: _Bell) -> None:
    path = chat_wakes.store_dir() / "told.json"
    path.parent.mkdir(parents=True)
    path.write_text("[not json")
    await wake_receiver.WakeNotes().tell(bell, CHAT, "sch_a_1", due=DUE, said="x")
    assert len(bell.notes) == 1


@pytest.mark.asyncio
async def test_a_chat_with_nothing_waiting_leaves_the_file(bell: _Bell) -> None:
    from kiro_crew.channel_host import wake_notes

    notes = wake_receiver.WakeNotes()
    other = CHAT._replace(tab="tab-2")
    for chat in (CHAT, other):
        await notes.tell(bell, chat, "w", due=DUE, said="x")
    await notes.forget(CHAT)
    assert list(wake_notes._load()) == [other.inbox]


@pytest.mark.asyncio
async def test_a_note_that_was_not_stored_is_tried_again(bell: _Bell) -> None:
    notes = wake_receiver.WakeNotes()
    bell.stores = False
    await notes.tell(bell, CHAT, "w", due=DUE, said="x")
    bell.stores = True
    await notes.tell(bell, CHAT, "w", due=DUE, said="x")
    await notes.tell(bell, CHAT, "w", due=DUE, said="x")
    # The same key: the second try takes the place of the first.
    assert [note["key"] for note in bell.notes] == ["wake:w", "wake:w"]


@pytest.mark.asyncio
async def test_a_failed_save_is_tried_again_with_no_second_note(
    bell: _Bell, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.channel_host import wake_notes

    def full(_told: Any) -> None:
        raise OSError("disk full")

    notes = wake_receiver.WakeNotes()
    with monkeypatch.context() as broken:
        broken.setattr(wake_notes, "_save", full)
        await notes.tell(bell, CHAT, "w", due=DUE, said="x")
    await notes.tell(bell, CHAT, "w", due=DUE, said="x")
    assert wake_notes._load() == {CHAT.inbox: "w"}
    assert len(bell.notes) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode, private", [("persistent", False), (None, False), ("incognito", True), ("gone", True)]
)
async def test_an_export_leaves_out_a_private_chats_reminder(
    bell: _Bell, mode: str | None, private: bool
) -> None:
    if mode == "gone":
        bell.conversation_log.found.clear()
    else:
        bell.conversation_log.found[CHAT.history]["memory_mode"] = mode
    await wake_receiver.WakeNotes().tell(bell, CHAT, "w", due=DUE, said="x")
    assert bell.notes[0]["restricted"] is private


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tab", "history", "linked", "opens"),
    [
        ("result-7", "taskrunner_7", "taskrunner:7", "taskrunner:7"),
        ("slack_1785.08", "slack_1785.08", "slack:1785.08", "slack:1785.08"),
        # Shown without its channel session: its turns run on dashboard:slack_1785.08, and
        # no transcript has that name.
        ("slack_1785.08", "slack_1785.08", "", "slack_1785.08"),
    ],
)
async def test_resume_opens_the_chats_own_transcript(
    bell: _Bell, tab: str, history: str, linked: str, opens: str
) -> None:
    chat = chat_wakes.Conversation(tab, history, CHAT.born)
    bell.sessions = SimpleNamespace(channel_key_for_stem=lambda stem: linked)
    bell.conversation_log.found[history] = {"created_at": CHAT.born}
    await wake_receiver.WakeNotes().tell(bell, chat, "w", due=DUE, said="x")
    assert bell.notes[0]["meta"] == {"slot": tab, "history_key": opens}


@pytest.mark.asyncio
async def test_a_deleted_chats_note_promises_nothing_and_opens_nothing(bell: _Bell) -> None:
    bell.conversation_log.found.clear()
    await wake_receiver.WakeNotes().tell(bell, CHAT, "sch_a_1", due=DUE, said="Pay the rent")
    (note,) = bell.notes
    assert note["title"] == "Wake-up of a deleted chat"
    assert note["body"] == (
        "“Pay the rent” was due 2026-12-28 12:00 PST. Its chat is deleted, so it cannot come."
    )
    assert note["meta"] == {} and note["i18n"]["id"] == "wake_chat_deleted"
    # A subscribed event of such a chat is nobody's reminder.
    await wake_receiver.WakeNotes().tell(bell, CHAT, "evt_a_1", due=DUE, said="")
    assert len(bell.notes) == 1


@pytest.mark.asyncio
async def test_a_chat_in_the_trash_can_still_come_back(bell: _Bell, tmp_path: Path) -> None:
    from kiro_crew.session_storage import STAGE_CREW_LEAF

    bell.conversation_log.found.clear()
    staged = tmp_path / "trash" / "batch" / STAGE_CREW_LEAF
    staged.mkdir(parents=True)
    (staged / f"{CHAT.history}.jsonl").write_text("{}\n")
    await wake_receiver.WakeNotes().tell(bell, CHAT, "sch_a_1", due=DUE, said="x")
    assert bell.notes[0]["i18n"]["id"] == "wake_waits"


@pytest.mark.asyncio
@pytest.mark.parametrize("own", [True, False])
async def test_only_the_chats_own_text_reaches_the_note(
    bell: _Bell, monkeypatch: pytest.MonkeyPatch, own: bool
) -> None:
    async def closed(*_a: Any, **_k: Any) -> NotNow:
        return NotNow(inbox_worker.NOT_OPEN)

    monkeypatch.setattr(inbox_worker, "_receive", closed)
    monkeypatch.setattr(wake_rights, "event_follows", lambda inbox, event: True)
    monkeypatch.setattr(wake_rights, "runs_in_chat_mode", lambda inbox, event: own)
    monkeypatch.setattr(chat_wakes, "_is_gone", lambda state, chat, late: False)
    wakes = build(SimpleNamespace(dashboard_state=bell), {"path": "w.db", "account": "a"})
    event = {"id": "sch_a_1", "type": "kiro.schedule.due", "data": {"text": "secret", "due": DUE}}
    await wakes.reader._receive(CHAT, Message("d1", "crew", event), audited={})
    assert ("secret" in bell.notes[0]["body"]) is own


@pytest.mark.asyncio
async def test_a_deleted_bots_reminder_reaches_the_person_and_nothing_waits(
    bell: _Bell, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its chat is kept but can neither run a turn nor be opened, in an open tab either."""
    chat = Conversation("member-momo", "dashboard_member-momo", CHAT.born)
    bell.conversation_log.found[chat.history] = {"created_at": chat.born, "title": "momo"}
    monkeypatch.setattr(bot_inbox, "bot_is_gone", lambda slug: slug == "momo")
    delivered = AsyncMock(return_value=None)
    monkeypatch.setattr(inbox_worker, "_receive", delivered)
    monkeypatch.setattr(wake_rights, "event_follows", lambda inbox, event: True)
    monkeypatch.setattr(wake_rights, "runs_in_chat_mode", lambda inbox, event: True)
    wakes = build(SimpleNamespace(dashboard_state=bell), {"path": "w.db", "account": "a"})
    forgotten = AsyncMock()
    monkeypatch.setattr(wakes, "_forget", forgotten)
    ended: list[str] = []
    monkeypatch.setattr(wakes, "_end", lambda event_id, _outcome: ended.append(event_id))
    event = {"id": "sch_a_1", "type": "kiro.schedule.due", "data": {"text": "Pay", "due": DUE}}
    message = Message("d1", "crew", event)

    bell.stores = False
    assert await wakes.reader._receive(chat, message, audited={}) is not None, "tried again"
    assert not ended
    bell.stores = True
    bell.notes.clear()
    assert await wakes.reader._receive(chat, message, audited={}) is None
    (note,) = bell.notes
    assert note["title"] == "Wake-up of a deleted Bot"
    assert note["body"] == (
        "“Pay” was due 2026-12-28 12:00 PST. Its Bot is deleted, so it cannot come."
    )
    assert note["meta"] == {} and note["i18n"]["id"] == "wake_bot_deleted"
    assert ended == ["sch_a_1"] and forgotten.await_count == 1
    delivered.assert_not_awaited()

    # Its transcript in Trash keeps no schedule: nothing comes back to a deleted Bot.
    monkeypatch.setattr(chat_wakes, "_is_trashed", lambda _chat: True)
    job = SimpleNamespace(id="j", schedule=SimpleNamespace(kind="cron"))
    removed = AsyncMock(return_value=False)
    wakes.cron = SimpleNamespace(remove_job_async=removed)
    monkeypatch.setattr(wakes, "_jobs_of", lambda _chat: [job])
    await type(wakes)._forget(wakes, chat, bell, 0)
    assert removed.await_count == 1

    # Another Bot's chat, and an ordinary one, take their turns as before.
    for other in (chat._replace(tab="member-ada"), CHAT):
        assert not wakes.reader.bot_is_deleted(other)
        await wakes.reader._receive(other, message, audited={})
    assert delivered.await_count == 2 and len(bell.notes) == 1


@pytest.mark.asyncio
async def test_a_bot_deleted_after_the_note_that_it_waits_gets_the_other_note(
    bell: _Bell, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also when it is deleted while its closed tab is looked for."""
    chat = Conversation("member-momo", "dashboard_member-momo", CHAT.born)
    bell.conversation_log.found[chat.history] = {"created_at": chat.born, "title": "momo"}
    gone = [False]
    monkeypatch.setattr(bot_inbox, "bot_is_gone", lambda _slug: gone[0])
    monkeypatch.setattr(wake_rights, "event_follows", lambda inbox, event: True)
    monkeypatch.setattr(wake_rights, "runs_in_chat_mode", lambda inbox, event: True)
    deletes = False

    async def not_open(*_args: Any, **_kwargs: Any) -> NotNow:
        gone[0] = deletes
        return NotNow(inbox_worker.NOT_OPEN)

    monkeypatch.setattr(inbox_worker, "_receive", not_open)
    wakes = build(SimpleNamespace(dashboard_state=bell), {"path": "w.db", "account": "a"})
    event = {"id": "sch_a_1", "type": "kiro.schedule.due", "data": {"text": "Pay", "due": DUE}}
    message = Message("d1", "crew", event)

    assert await wakes.reader._receive(chat, message, audited={}) is not None
    deletes = True
    assert await wakes.reader._receive(chat, message, audited={}) is None
    waits, deleted = bell.notes
    assert waits["i18n"]["id"] == "wake_waits_named"
    assert deleted["i18n"]["id"] == "wake_bot_deleted"
    assert waits["key"] == deleted["key"], "the bell shows the second in place of the first"


@pytest.mark.parametrize("due", [DUE * 1000, -1, float("nan"), True, "soon"])
def test_a_due_time_no_clock_shows_is_now(due: Any) -> None:
    assert chat_wakes.due_of({"data": {"due": due}}, 5.0) == 5.0


# ── The row ──


def _line(text: str, *, crew: bool = True) -> str:
    event = {"id": "sch_a_1", "data": {"text": text, "due": DUE}}
    return wake_line(Message("d1", "crew", event), crew=crew, now=DUE)


def _shown(text: str, meta: dict[str, Any]) -> str:
    """*text* without the spans of *meta*, as the dashboard counts them: UTF-16 units."""
    raw, out, at = text.encode("utf-16-le"), b"", 0
    for start, end in meta[WAKE_META_KEY]["envelope"]:
        out, at = out + raw[2 * at : 2 * start], end
    return (out + raw[2 * at :]).decode("utf-16-le")


@pytest.mark.parametrize("crew", [True, False])
@pytest.mark.parametrize("text", ["Water the plants.", "", "[note] 💧 water"])
def test_a_wake_ups_row_says_where_the_reminder_starts(text: str, crew: bool) -> None:
    line = _line(text, crew=crew)
    assert _shown(line, wake_receiver.row_meta(line, [line])) == text


def test_a_turn_of_several_wake_ups_shows_every_reminder() -> None:
    lines = [_line("💧 one"), _line("two")]
    text = "\n\n".join(["[2 events waited for this chat, oldest first]", *lines])
    assert _shown(text, wake_receiver.row_meta(text, lines)) == "💧 one\n\ntwo"


def test_no_client_can_mark_its_own_text_as_a_wake_up() -> None:
    assert WAKE_META_KEY in RESERVED_ROW_META_KEYS


@pytest.mark.asyncio
async def test_the_row_of_a_started_turn_carries_the_mark(tmp_path: Path) -> None:
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("tab-1")
    line = _line("Water the plants.")

    async def turn(*_a: Any) -> None:
        return None

    assert slot.enqueue_or_run_prompt(
        line, turn, state, extra_meta=wake_receiver.row_meta(line, [line])
    )
    await slot.task
    row = slot.messages[-1]
    assert row["role"] == "user" and row["meta"][WAKE_META_KEY] == {
        "envelope": [[0, line.index("Water")]]
    }
