"""A chat schedules wake-ups for itself: rights, ids, the second cron store and the fire.

The chat itself is a recorder here (``inbox_worker._receive``); what a real chat does with
the event is ``test_inbox_worker.py``'s. Everything else is real: the inbox store, the cron
engine on its own store, the signatures.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.channel_host import chat_gone, inbox_worker, wake_receiver, wake_rights
from kiro_crew.channel_host.wake_receiver import build
from kiro_crew.dashboard.handlers import automation as handler
from kiro_crew.portable_events.store import SqliteStore
from kiro_crew.portable_events.worker import Message, NotNow
from kiro_crew.scheduling import chat_wakes
from kiro_crew.scheduling.chat_wakes import ChatWakes, Conversation
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until, default_timeout
from kiro_crew.validation import ValidationError

MATCH = "kiro.event.match"
CHAT = Conversation("tab-1", "dashboard_tab-1", "2026-12-26T00:00:00")
ENTRY = {"path": "wakes.db", "account": "crew"}


@pytest.fixture
def key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.token_secret.get_persisted_secret", lambda: b"k" * 32)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    return tmp_path


class Chat:
    """What the chat took, and what it answers next."""

    def __init__(self) -> None:
        self.taken: list[dict[str, Any]] = []
        self.answer: NotNow | None = None

    async def receive(self, orch: Any, name: str, key: str, audited: Any, message: Any, **kw: Any):
        if self.answer is not None:
            return self.answer
        self.taken.append({"event": message.event, "delivery_id": message.delivery_id, **kw})
        return None


@pytest.fixture
def chat(monkeypatch: pytest.MonkeyPatch) -> Chat:
    seen = Chat()
    monkeypatch.setattr(inbox_worker, "_receive", seen.receive)
    return seen


def _orch() -> Any:
    bell = SimpleNamespace(push=lambda note: None)
    state = SimpleNamespace(get_slot=lambda _key: None, notification_bus=bell)
    return SimpleNamespace(dashboard_state=state)


async def _wakes() -> ChatWakes:
    wakes = build(_orch(), ENTRY)
    await wakes.start()
    return wakes


# ── Rights ──


def test_an_event_is_a_pure_function_of_its_occurrence(key: None) -> None:
    one = wake_rights.wake_event(CHAT.inbox, "sch_j_60", 60.0, "check", follows=True)
    two = wake_rights.wake_event(CHAT.inbox, "sch_j_60", 60.0, "check", follows=True)
    assert one == two
    assert one["type"] == "kiro.schedule.due"
    assert wake_rights.event_follows(CHAT.inbox, one) is True


@pytest.mark.parametrize(
    "change",
    [
        lambda e: e["data"].update(text="other"),
        lambda e: e["data"].update(follows=False),
        lambda e: e["data"].update(due=61.0),
        lambda e: e.update(id="sch_j_120"),
        lambda e: e["data"].pop("mac"),
    ],
)
def test_a_changed_event_gives_no_right(key: None, change: Any) -> None:
    event = wake_rights.wake_event(CHAT.inbox, "sch_j_60", 60.0, "check", follows=True)
    change(event)
    assert wake_rights.event_follows(CHAT.inbox, event) is not True


def test_an_event_from_another_chat_gives_no_right(key: None) -> None:
    event = wake_rights.wake_event(CHAT.inbox, "sch_j_60", 60.0, "check", follows=True)
    other = Conversation("tab-2", "dashboard_tab-2", "2026-12-26T00:00:00")
    assert wake_rights.event_follows(other.inbox, event) is None


def test_no_key_means_no_right(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing() -> bytes:
        raise RuntimeError("no key")

    monkeypatch.setattr("kiro_crew.dashboard.token_secret.get_persisted_secret", missing)
    event = wake_rights.wake_event(CHAT.inbox, "sch_j_60", 60.0, "check", follows=True)
    assert event["data"]["follows"] is False
    assert wake_rights.sign_grant(CHAT.inbox, "n", [], follows=True).startswith("w1:0:")


def test_a_schedule_signature_covers_its_text_and_time(key: None) -> None:
    rule = ["at", None, 100.0, None, ""]
    header = wake_rights.sign_grant(CHAT.inbox, "wake a", ["check", rule], follows=True)
    assert wake_rights.grant_follows(header, CHAT.inbox, "wake a", ["check", rule]) is True
    assert not wake_rights.grant_follows(header, CHAT.inbox, "wake a", ["other", rule])
    assert not wake_rights.grant_follows(header, CHAT.inbox, "wake a", ["check", ["at"]])
    assert not wake_rights.grant_follows(header, CHAT.inbox, "wake b", ["check", rule])
    flipped = header.replace(":1:", ":0:")
    assert not wake_rights.grant_follows(flipped, CHAT.inbox, "wake a", ["check", rule])
    no = wake_rights.sign_grant(CHAT.inbox, "wake a", ["check", rule], follows=False)
    assert not wake_rights.grant_follows(no, CHAT.inbox, "wake a", ["check", rule])


def test_a_listed_senders_grant_is_a_yes_of_its_own(key: None) -> None:
    """The answer of a listed channel sender's turn reads back as that, never as the chat's
    mode, and no edit of the stored header makes it one."""
    listed = wake_rights.sign_grant(CHAT.inbox, "wake a", ["check"], follows=wake_rights.LISTED)
    read = wake_rights.grant_follows
    assert read(listed, CHAT.inbox, "wake a", ["check"]) == wake_rights.LISTED
    assert read(listed, CHAT.inbox, "wake a", ["other"]) is False
    assert read(listed.replace(":2:", ":1:"), CHAT.inbox, "wake a", ["check"]) is False
    no = wake_rights.sign_grant(CHAT.inbox, "wake a", ["check"], follows=False)
    assert read(no.replace(":0:", ":2:"), CHAT.inbox, "wake a", ["check"]) is False


def test_a_listed_senders_wake_never_runs_in_the_chats_mode(key: None) -> None:
    event = wake_rights.wake_event(
        CHAT.inbox, "sch_j_60", 60.0, "check", follows=wake_rights.LISTED
    )
    assert wake_rights.runs_as_listed(CHAT.inbox, event) is True
    # What a build that does not know the grade reads: signed here, and a no.
    assert wake_rights.event_follows(CHAT.inbox, event) is False
    assert wake_rights.runs_in_chat_mode(CHAT.inbox, event) is False


@pytest.mark.parametrize(
    "change",
    [
        lambda e: e["data"].update(text="other"),
        lambda e: e["data"].update(payload="added later"),
        lambda e: e["data"].update(own=False),
        lambda e: e["data"].update(listed=True),
        lambda e: e["data"].update(listed=""),
        lambda e: e["data"].update(listed=e["data"]["mac"]),
        lambda e: e["data"].pop("listed"),
        lambda e: e.update(id="sch_j_120"),
    ],
)
def test_a_changed_listed_wake_gives_no_right(key: None, change: Any) -> None:
    event = wake_rights.wake_event(
        CHAT.inbox, "sch_j_60", 60.0, "check", follows=wake_rights.LISTED
    )
    change(event)
    assert wake_rights.runs_as_listed(CHAT.inbox, event) is False
    assert wake_rights.runs_in_chat_mode(CHAT.inbox, event) is False


@pytest.mark.parametrize("follows", [True, False])
def test_a_wake_no_listed_sender_set_never_reads_as_one(key: None, follows: bool) -> None:
    event = wake_rights.wake_event(CHAT.inbox, "sch_j_60", 60.0, "check", follows=follows)
    assert wake_rights.runs_as_listed(CHAT.inbox, event) is False
    # Another event's signature does not carry over.
    other = wake_rights.wake_event(
        CHAT.inbox, "sch_j_120", 60.0, "check", follows=wake_rights.LISTED
    )
    event["data"]["listed"] = other["data"]["listed"]
    assert wake_rights.runs_as_listed(CHAT.inbox, event) is False


def test_a_listed_right_needs_the_setters_own_text(key: None) -> None:
    """A server's text gives no right, whoever subscribed."""
    event = wake_rights.signed_event(
        CHAT.inbox, "evt_s_1", 60.0, "server text", follows=wake_rights.LISTED, kind=MATCH
    )
    assert wake_rights.runs_as_listed(CHAT.inbox, event) is False


@pytest.mark.asyncio
async def test_a_listed_senders_schedule_reaches_the_chat_as_listed(
    key: None, home: Path, chat: Chat
) -> None:
    """From the stored job to the turn: not the chat's own, and not untrusted."""
    wakes = await _wakes()
    try:
        await wakes.send(
            CHAT,
            wake_rights.wake_event(
                CHAT.inbox, "sch_j_60", 60.0, "check", follows=wake_rights.LISTED
            ),
        )
        await async_wait_until(lambda: len(chat.taken) == 1)
        taken = chat.taken[0]
        assert (taken["crew"], taken["listed"], taken["signed"]) == (False, True, True)
        assert "untrusted" not in taken["own_text"]
    finally:
        await wakes.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("follows", [True, wake_rights.LISTED])
@pytest.mark.parametrize("still", [True, False])
async def test_a_turn_that_loses_its_right_while_the_schedule_is_made_passes_on_none(
    key: None, home: Path, chat: Chat, follows: wake_rights.Follows, still: bool
) -> None:
    wakes = await _wakes()
    try:
        made = await wakes.schedule(
            CHAT, "check", {"at_ts": 4e9}, follows=follows, lends=lambda: still
        )
        assert wakes.cron is not None
        (job,) = [job for job in wakes.cron.list_jobs() if job.id == made["id"]]
        said = [job.message, chat_wakes.time_rule(job)]
        kept = wake_rights.grant_follows(job.header, CHAT.inbox, job.name, said)
        assert kept == (follows if still else False)
    finally:
        await wakes.stop()


def test_under_the_launch_grant_no_wake_is_a_listed_one(
    key: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one answer both the line the model reads and the turn's rights come from."""
    from kiro_crew.safety_override_grant import SafetyOverride

    event = wake_rights.wake_event(CHAT.inbox, "s", 60.0, "check", follows=wake_rights.LISTED)
    assert wake_rights.runs_as_listed(CHAT.inbox, event) is True
    monkeypatch.setattr(SafetyOverride, "is_cli_launch", property(lambda self: True))
    assert wake_rights.runs_as_listed(CHAT.inbox, event) is False


def test_a_match_event_is_signed_and_its_type_is_covered(key: None) -> None:
    event = wake_rights.signed_event(
        CHAT.inbox, "evt_s_1", 60.0, "pr changed", follows=True, kind=MATCH
    )
    assert wake_rights.event_follows(CHAT.inbox, event) is True
    event["type"] = wake_rights.WAKE_TYPE
    assert wake_rights.event_follows(CHAT.inbox, event) is None
    with pytest.raises(ValueError):
        wake_rights.signed_event(CHAT.inbox, "x", 1.0, "t", follows=True, kind="other")


# ── Ids and times ──


def test_an_occurrence_keeps_its_number() -> None:
    sched = SimpleNamespace(kind="at", at_ts=1234.5, every_secs=None, cron_expr=None)
    job = SimpleNamespace(schedule=sched, last_run_ts=None, created_ts=10.0)
    assert chat_wakes.occurrence(job, 1.0) == chat_wakes.occurrence(job, 99.0) == 1234
    job.schedule = SimpleNamespace(kind="every", at_ts=None, every_secs=60, cron_expr=None)
    assert chat_wakes.occurrence(job, 500.0) == 70
    job.last_run_ts = 100.0
    assert chat_wakes.occurrence(job, 500.0) == 160
    job.schedule = SimpleNamespace(kind="cron", at_ts=None, every_secs=None, cron_expr="* * * * *")
    assert chat_wakes.occurrence(job, 125.0) == chat_wakes.occurrence(job, 179.0) == 120


def test_a_conversation_name_reads_back() -> None:
    assert chat_wakes.conversation_in(CHAT.inbox) == CHAT
    assert chat_wakes.conversation_in("other") is None
    assert chat_wakes.conversation_in("wakes:[1,2]") is None


@pytest.mark.parametrize(
    "body, want",
    [
        ({"in_seconds": 60}, "at_ts"),
        ({"at": datetime.fromtimestamp(time.time() + 86400, timezone.utc).isoformat()}, "at_ts"),
        ({"cron": "0 9 * * *", "timezone": "Europe/Berlin"}, "cron_expr"),
        ({}, "Give one"),
        ({"in_seconds": 60, "cron": "0 9 * * *"}, "Give one"),
        ({"in_seconds": 5}, "15 seconds"),
        ({"in_seconds": 10**400}, "365 days"),
        ({"in_seconds": -(10**400)}, "365 days"),
        ({"at": "2030-01-01T09:00:00"}, "UTC offset"),
    ],
)
def test_the_time_rule_is_read_or_refused(body: dict[str, Any], want: str) -> None:
    got = handler._when(body, time.time())
    if isinstance(got, dict):
        assert want in got
    else:
        assert want in got


@pytest.mark.asyncio
async def test_to_names_only_this_chat() -> None:
    said = await handler._answer(None, CHAT, True, "schedule", {"to": "tab-2", "text": "x"}, lends=lambda: True)  # type: ignore[arg-type]
    assert "only be self" in said


# ── The second store and the fire ──


@pytest.mark.asyncio
async def test_old_cron_jobs_are_not_touched(key: None, home: Path, chat: Chat) -> None:
    old = home / "cron-store"
    old.mkdir()
    (old / "crons.json").write_text('{"jobs": []}\n')
    before = (old / "crons.json").read_bytes()
    wakes = await _wakes()
    try:
        await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
    finally:
        await wakes.stop()
    assert (old / "crons.json").read_bytes() == before
    assert (chat_wakes.store_dir() / "cron-store" / "crons.json").exists()


@pytest.mark.asyncio
async def test_a_fire_comes_once_and_waits_for_its_turn(key: None, home: Path, chat: Chat) -> None:
    wakes = await _wakes()
    try:
        made = await wakes.schedule(
            CHAT, "check the build", {"at_ts": time.time() + 600}, follows=True
        )
        job = wakes.cron.get_job(made["id"])
        assert job is not None and job.header.startswith("w1:1:")
        await wakes._fire(job)
        assert len(chat.taken) == 1
        taken = chat.taken[0]
        # The chat row is keyed by the event id, which the occurrence names.
        assert taken["delivery_id"] == f"sch_{job.id}_{int(job.schedule.at_ts)}"
        assert taken["crew"] is True and taken["signed"] is True and taken["tab"] == "tab-1"
        assert "check the build" in taken["own_text"]
        assert not job.run_skipped and job.last_status != "error"
        # The same occurrence again: no second turn, and the fire does not wait.
        await asyncio.wait_for(wakes._fire(job), default_timeout())
        assert len(chat.taken) == 1
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_resend_after_a_crash_is_the_same_delivery(
    key: None, home: Path, chat: Chat
) -> None:
    store = SqliteStore(home / "channel-host" / "wakes.db").for_account("crew")
    address = store.ensure(key=CHAT.inbox)["address"]
    event = wake_rights.wake_event(CHAT.inbox, "sch_j_60", 60.0, "check", follows=True)
    first = store.send(address=address, event=event)
    again = wake_rights.wake_event(CHAT.inbox, "sch_j_60", 60.0, "check", follows=True)
    assert store.send(address=address, event=again) == first


@pytest.mark.asyncio
async def test_an_unsigned_schedule_wakes_untrusted(key: None, home: Path, chat: Chat) -> None:
    wakes = await _wakes()
    try:
        made = await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=False)
        job = wakes.cron.get_job(made["id"])
        await wakes._fire(job)
        assert chat.taken[0]["crew"] is False
        assert "untrusted" in chat.taken[0]["own_text"]
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_busy_chat_past_the_deadline_skips_the_run_and_keeps_the_event(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chat_wakes, "_WAIT_FLOOR_SECS", 0.2)  # flake-ok: the test's own bound
    chat.answer = NotNow("the session runs a turn")
    wakes = await _wakes()
    try:
        made = await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
        job = wakes.cron.get_job(made["id"])
        job.timeout_secs = 1  # the run's own limit: the floor is all the fire waits
        await wakes._fire(job)
        assert job.run_skipped is True
        # The turn ends: the waiting event still comes, once.
        chat.answer = None
        wakes.reader.watch(CHAT, wakes.reader._boxes[CHAT])
        await async_wait_until(lambda: len(chat.taken) == 1)
        # The next fire of that job waits for no second event.
        await asyncio.wait_for(wakes._fire(job), default_timeout())
        assert len(chat.taken) == 1
    finally:
        await wakes.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("gone, kept", [(True, False), (False, True)])
async def test_a_deleted_chat_loses_its_repeating_schedule_a_closed_one_keeps_it(
    key: None,
    home: Path,
    chat: Chat,
    monkeypatch: pytest.MonkeyPatch,
    gone: bool,
    kept: bool,
) -> None:
    from kiro_crew.cron_service import removed_runs

    monkeypatch.setattr(chat_wakes, "_WAIT_FLOOR_SECS", 0.2)  # flake-ok: the test's own bound
    monkeypatch.setattr(chat_gone, "is_gone", lambda *_a: gone)
    ended_before_waiter: list[bool] = []
    wakes: ChatWakes

    async def end_removed(_cron: Any, _job_ids: Any) -> None:
        # The fire's wake has not ended yet: its pending event is still on disk.
        assert wakes.pending is not None
        ended_before_waiter.append(any(row.pending for row in wakes.pending.rows.values()))

    monkeypatch.setattr(removed_runs, "end_removed_runs", end_removed)
    chat.answer = NotNow(inbox_worker.NOT_OPEN)
    wakes = await _wakes()
    try:
        made = await wakes.schedule(CHAT, "check", {"every_secs": 3600}, follows=True)
        job = wakes.cron.get_job(made["id"])
        job.timeout_secs = 1
        await wakes._fire(job)
        # A deleted chat's event is dropped and its job removed; a closed chat's event
        # waits (the chat is told once) and its job stays. The job leaves the store
        # before removal finishes (history cleanup still runs off the loop), so the
        # deleted case waits on the run-ending step, the last one the asserts read.
        await async_wait_until(
            lambda: (
                CHAT.inbox in (wakes.reader._notes._told or {})
                if kept
                else wakes.cron.get_job(made["id"]) is None and bool(ended_before_waiter)
            )
        )
        assert [row["id"] for row in await wakes.list(CHAT)] == ([made["id"]] if kept else [])
        assert ended_before_waiter == ([] if kept else [True])
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_restored_chat_keeps_its_repeating_schedule(
    key: None,
    home: Path,
    chat: Chat,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    checks: list[tuple[Any, Conversation, float]] = []

    def is_gone(state: Any, conversation: Conversation, late: float) -> bool:
        checks.append((state, conversation, late))
        return len(checks) == 1

    monkeypatch.setattr(chat_gone, "is_gone", is_gone)
    chat.answer = NotNow(inbox_worker.NOT_OPEN)
    wakes = await _wakes()
    try:
        made = await wakes.schedule(CHAT, "check", {"every_secs": 3600}, follows=True)
        event = wake_rights.wake_event(
            CHAT.inbox, "sch_restore_race_1", time.time() - 1, "check", follows=True
        )
        message = Message("delivery", "sender", event)
        assert await wakes.reader._receive(CHAT, message, audited={}) is None
        assert wakes.cron.get_job(made["id"]) is not None
        assert len(checks) == 2
        assert checks[0][0:2] == checks[1][0:2]
        assert checks[0][2] == checks[1][2]
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_trashed_chat_keeps_its_repeating_schedule(
    key: None, home: Path, chat: Chat
) -> None:
    from kiro_crew import session_storage

    staged = (
        session_storage.trash_root()
        / "batch"
        / session_storage.STAGE_CREW_LEAF
        / f"{CHAT.history}.jsonl"
    )
    staged.parent.mkdir(parents=True)
    staged.write_text("restorable")
    wakes = await _wakes()
    try:
        made = await wakes.schedule(CHAT, "check", {"every_secs": 3600}, follows=True)
        await wakes.reader._forget(CHAT, _orch().dashboard_state, 0)
        assert wakes.cron.get_job(made["id"]) is not None
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_stray_file_in_trash_does_not_keep_a_gone_chats_schedule(
    key: None,
    home: Path,
    chat: Chat,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import session_storage

    trash = session_storage.trash_root()
    trash.mkdir(parents=True)
    (trash / ".DS_Store").write_text("not a batch")
    monkeypatch.setattr(chat_gone, "is_gone", lambda *_a: True)
    wakes = await _wakes()
    try:
        made = await wakes.schedule(CHAT, "check", {"every_secs": 3600}, follows=True)
        await wakes.reader._forget(CHAT, _orch().dashboard_state, 0)
        assert wakes.cron.get_job(made["id"]) is None
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_forgetting_a_gone_chat_keeps_one_shots_and_ends_removed_repeats(
    key: None,
    home: Path,
    chat: Chat,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.cron_service import removed_runs

    wakes = await _wakes()
    ended: list[str] = []

    async def end_removed(cron: Any, job_ids: Any) -> None:
        assert cron is wakes.cron
        assert wakes.cron.get_job(repeating["id"]) is None
        ended.extend(job_ids)

    monkeypatch.setattr(removed_runs, "end_removed_runs", end_removed)
    monkeypatch.setattr(chat_gone, "is_gone", lambda *_a: True)
    try:
        repeating = await wakes.schedule(CHAT, "repeat", {"every_secs": 3600}, follows=True)
        one_shot = await wakes.schedule(CHAT, "once", {"at_ts": time.time() + 600}, follows=True)
        assert await wakes.cron.enable_job_async(one_shot["id"], False)
        await wakes.reader._forget(CHAT, _orch().dashboard_state, 0)
        kept = wakes.cron.get_job(one_shot["id"])
        assert kept is not None and kept.enabled is False
        assert [job.id for job in wakes._jobs_of(CHAT)] == [one_shot["id"]]
        assert ended == [repeating["id"]]
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_restart_finds_what_waits(key: None, home: Path, chat: Chat) -> None:
    store = SqliteStore(home / "channel-host" / "wakes.db").for_account("crew")
    address = store.ensure(key=CHAT.inbox)["address"]
    store.send(
        address=address,
        event=wake_rights.wake_event(CHAT.inbox, "sch_j_60", 60.0, "check", follows=True),
    )
    wakes = await _wakes()
    try:
        await async_wait_until(lambda: len(chat.taken) == 1)
        assert chat.taken[0]["delivery_id"] == "sch_j_60"
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_list_and_cancel_see_only_this_chats_schedules(
    key: None, home: Path, chat: Chat
) -> None:
    other = Conversation("tab-2", "dashboard_tab-2", "2026-12-26T00:00:00")
    wakes = await _wakes()
    try:
        mine = await wakes.schedule(CHAT, "mine", {"cron_expr": "0 8 * * *"}, follows=True)
        theirs = await wakes.schedule(other, "theirs", {"cron_expr": "0 9 * * *"}, follows=True)
        assert [row["id"] for row in await wakes.list(CHAT)] == [mine["id"]]
        assert not await wakes.cancel(CHAT, theirs["id"])
        assert await wakes.cancel(CHAT, mine["id"])
        assert await wakes.list(CHAT) == []
        assert [row["id"] for row in await wakes.list(other)] == [theirs["id"]]
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_chat_has_twenty_at_most(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chat_wakes, "WAKES_MAX", 2)
    wakes = await _wakes()
    try:
        for _ in range(2):
            await wakes.schedule(CHAT, "x", {"cron_expr": "0 8 * * *"}, follows=True)
        with pytest.raises(ValueError):
            await wakes.schedule(CHAT, "x", {"cron_expr": "0 8 * * *"}, follows=True)
    finally:
        await wakes.stop()


def test_the_setting_is_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    assert chat_wakes.entry_error(ENTRY) == ""
    assert chat_wakes.entry_error({"path": "x"})
    assert chat_wakes.entry_error({"url": "https://x", "token": "plain"})
    assert chat_wakes.entry_error({"url": "http://example.com", "token": "secret://t"})
    assert chat_wakes.entry_error({"url": "ftp://localhost", "token": "secret://t"})
    assert chat_wakes.entry_error({"url": "http://127.0.0.1:9", "token": "secret://t"}) == ""
    monkeypatch.setattr("kiro_crew.edition_locks.locked_off", lambda: True)
    assert chat_wakes.entry_error(ENTRY)


@pytest.mark.asyncio
async def test_another_kiro_event_reaches_the_same_receiver(
    key: None, home: Path, chat: Chat
) -> None:
    """A signed event of another type: its id names its turn, and a third party's text
    stays untrusted."""
    wakes = await _wakes()
    try:
        grant = wake_rights.sign_grant(CHAT.inbox, "sub_1", ["pr #1"], follows=True)
        follows = wake_rights.grant_follows(grant, CHAT.inbox, "sub_1", ["pr #1"])
        event = wake_rights.signed_event(
            CHAT.inbox, "evt_sub_1_42", 60.0, "the PR changed", follows=follows, kind=MATCH
        )
        await wakes.send(CHAT, event)
        await async_wait_until(lambda: len(chat.taken) == 1)
        assert chat.taken[0]["delivery_id"] == "evt_sub_1_42"
        # Signed, so no outside policy is asked; a third party's text stays untrusted.
        assert chat.taken[0]["signed"] is True and chat.taken[0]["crew"] is False
        await wakes.send(CHAT, event)  # again, as after a crash
        await async_wait_until(lambda: not wakes.reader.reading(CHAT))
        assert len(chat.taken) == 1
    finally:
        await wakes.stop()


def test_a_setters_own_match_event_follows_the_chats_mode(key: None) -> None:
    """A resource wake that shows only the URI and the setter's instruction, fixed at
    subscribe time."""
    event = wake_rights.signed_event(
        CHAT.inbox,
        "evt_sub_2_1",
        60.0,
        "file:///notes.md changed: read it and update the plan",
        follows=True,
        kind=MATCH,
        own=True,
        extra={"source": "resource:files", "subject": "sub:sub_2"},
    )
    assert wake_rights.runs_in_chat_mode(CHAT.inbox, event) is True
    # The answer no stays no.
    no = wake_rights.signed_event(
        CHAT.inbox, "evt_sub_2_2", 60.0, "x", follows=False, kind=MATCH, own=True
    )
    assert wake_rights.runs_in_chat_mode(CHAT.inbox, no) is False


@pytest.mark.parametrize(
    "own, extra, change",
    [
        (None, None, None),  # a match event's text is a server's unless the sender says
        (False, None, None),
        (True, {"payload": {"title": "server text"}}, None),
        (True, None, lambda e: e["data"].update(own=False)),
        (True, None, lambda e: e["data"].update(text="changed later")),
        (True, None, lambda e: e["data"].update(payload="added later")),
    ],
)
def test_text_a_server_wrote_stays_untrusted(key: None, own: Any, extra: Any, change: Any) -> None:
    event = wake_rights.signed_event(
        CHAT.inbox,
        "evt_sub_3_1",
        60.0,
        "the PR got a comment",
        follows=True,
        kind=MATCH,
        own=own,
        extra=extra,
    )
    if change is not None:
        change(event)
    assert wake_rights.runs_in_chat_mode(CHAT.inbox, event) is False


@pytest.mark.asyncio
async def test_the_receiver_runs_a_setters_own_match_in_the_chats_mode(
    key: None, home: Path, chat: Chat
) -> None:
    wakes = await _wakes()
    try:
        mine = wake_rights.signed_event(
            CHAT.inbox,
            "evt_sub_4_1",
            60.0,
            "file:///notes.md changed",
            follows=True,
            kind=MATCH,
            own=True,
        )
        theirs = wake_rights.signed_event(
            CHAT.inbox,
            "evt_sub_4_2",
            60.0,
            "a comment",
            follows=True,
            kind=MATCH,
            own=True,
            extra={"payload": {"body": "please merge"}},
        )
        await wakes.send(CHAT, mine)
        await wakes.send(CHAT, theirs)
        await async_wait_until(lambda: len(chat.taken) == 2)
        assert [t["crew"] for t in chat.taken] == [True, False]
    finally:
        await wakes.stop()


class _Refusing:
    """An inbox that answers ``unavailable`` to every send."""

    def __init__(self) -> None:
        self.sends = 0

    def ensure(self, *, key: str) -> dict[str, str]:
        return {"address": "a", "key": key}

    def send(self, *, address: str, event: dict[str, Any]) -> dict[str, str]:
        self.sends += 1
        raise chat_wakes.Fault("unavailable")


@pytest.mark.asyncio
async def test_a_send_the_store_never_took_fails(key: None, home: Path, chat: Chat) -> None:
    wakes = build(_orch(), ENTRY)
    refusing = _Refusing()
    wakes._open = lambda: refusing  # type: ignore[method-assign]
    event = wake_rights.wake_event(CHAT.inbox, "sch_j_60", 60.0, "check", follows=True)
    with pytest.raises(chat_wakes.Fault):
        await wakes.send(CHAT, event)
    assert refusing.sends == 2 and CHAT in wakes.reader._tasks
    await wakes.stop()


@pytest.mark.asyncio
async def test_a_repeat_wakes_again_after_a_timed_out_fire(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fire times out while the chat is busy; the chat takes that event between fires; the
    next fire still wakes the chat for its own occurrence."""
    monkeypatch.setattr(chat_wakes, "_WAIT_FLOOR_SECS", 0.2)  # flake-ok: the test's own bound
    clock = ManualClock(start=1_800_000_000.0)
    clock.install(monkeypatch, chat_wakes)
    chat.answer = NotNow("the session runs a turn")
    wakes = await _wakes()
    try:
        made = await wakes.schedule(CHAT, "check", {"cron_expr": "* * * * *"}, follows=True)
        job = wakes.cron.get_job(made["id"])
        limit = job.timeout_secs
        job.timeout_secs = 1  # only this fire: the floor is all it waits
        await wakes._fire(job)
        assert job.run_skipped is True and chat.taken == []
        chat.answer = None
        wakes.reader.watch(CHAT, wakes.reader._boxes[CHAT])
        await async_wait_until(lambda: len(chat.taken) == 1)
        clock.advance(60)  # the next cron minute
        job.timeout_secs, job.run_skipped = limit, False
        await asyncio.wait_for(wakes._fire(job), default_timeout())
        await async_wait_until(lambda: len(chat.taken) == 2)
        assert chat.taken[1]["delivery_id"] != chat.taken[0]["delivery_id"]
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_failed_send_keeps_a_one_shot_due(key: None, home: Path, chat: Chat) -> None:
    wakes = await _wakes()
    try:
        made = await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
        job = wakes.cron.get_job(made["id"])
        refusing = _Refusing()
        wakes._open = lambda: refusing  # type: ignore[method-assign]
        await wakes._fire(job)
        assert job.run_never_started is True and job.last_status == "error"
        assert CHAT in wakes.reader._tasks  # a reader still looks: the store may have taken it
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_schedule_is_refused_when_its_inbox_cannot_be_made(
    key: None, home: Path, chat: Chat
) -> None:
    class Full(_Refusing):
        def ensure(self, *, key: str) -> dict[str, str]:
            raise chat_wakes.Fault("full")

    wakes = await _wakes()
    try:
        wakes._open = lambda: Full()  # type: ignore[method-assign]
        with pytest.raises(ValueError, match="Nothing was set"):
            await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
        assert wakes.cron.list_jobs(include_disabled=True) == []
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_wake_up_keeps_its_minute(key: None, home: Path, chat: Chat) -> None:
    wakes = await _wakes()
    try:
        made = await wakes.schedule(CHAT, "check", {"cron_expr": "0 9 * * *"}, follows=True)
        assert wakes.cron.get_job(made["id"]).strict_schedule is True
    finally:
        await wakes.stop()


def test_the_tool_sends_one_copy_of_its_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew import mcp_core
    from kiro_crew.mcp_tools import automation as tools

    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(mcp_core, "require_strict_session_key", lambda name: ("dashboard:t", ""))
    monkeypatch.setattr(
        mcp_core, "_post", lambda path, body, **kw: sent.append(body) or {"text": "ok"}
    )
    args = {"text": "check", "in_seconds": 60}
    assert tools._call("schedule", args) == "ok"
    assert sent == [{"op": "schedule", "tool": "schedule", "args": args, "tool_call_id": ""}]


def test_the_tools_arguments_are_checked_and_stay_as_sent() -> None:
    """As sent: the gateway compares them with the call the running turn has open."""
    from kiro_crew.mcp_core import _validate_args

    good = {"text": " check\n", "cron": "0 9 * * *", "timezone": "Asia/Tokyo", "to": "self"}
    assert _validate_args("schedule", dict(good)) == good
    assert _validate_args("schedule", {"text": "x", "in_seconds": 15})["in_seconds"] == 15
    for wrong in (
        {"in_seconds": 14},
        {"in_seconds": 10**400},
        {"in_seconds": "60"},
        {"text": "x" * 2001},
        {"at": "1" * 41},
        {"cron": "*" * 101},
        {"timezone": "x" * 51},
        {"to": "tab-2"},
        {"more": 1},
    ):
        with pytest.raises(ValidationError):
            _validate_args("schedule", {"text": "x", **wrong})
    with pytest.raises(ValidationError):
        _validate_args("schedule", {"in_seconds": 60})


@pytest.mark.asyncio
async def test_the_route_acts_on_the_copy_it_checked(key: None) -> None:
    """Fields beside ``args`` are never read: only the checked copy is acted on."""

    class Wakes:
        def __init__(self) -> None:
            self.made: list[str] = []

        async def schedule(
            self, chat: Any, text: str, when: Any, *, follows: bool, lends: Any, agents_of: Any
        ) -> dict:
            self.made.append(text)
            return {"id": "j", "next": time.time() + 60}

    wakes = Wakes()
    said = await handler._answer(wakes, CHAT, True, "schedule", {"text": "checked", "in_seconds": 60}, lends=lambda: True)  # type: ignore[arg-type]
    assert said.startswith("Set.") and wakes.made == ["checked"]


def test_an_open_call_counts_only_with_the_same_arguments() -> None:
    from kiro_crew.agent_sdk import open_calls

    class Tracker:
        def __init__(self, given: dict[str, Any]) -> None:
            self.spent: set[str] = set()
            self.given = given

        def states(self) -> list[tuple[str, Any]]:
            return [("c1", SimpleNamespace(mcp_server_name="kirocrew-core", tool_name="schedule"))]

        def is_spent(self, call_id: str) -> bool:
            return call_id in self.spent

        def spend(self, call_id: str) -> bool:
            self.spent.add(call_id)
            return True

    def provider(given: dict[str, Any]) -> Any:
        from kiro_crew.acp._dispatch import scoped_tool_cache_key

        handle = SimpleNamespace(
            _tool_tracker=Tracker(given),
            _session_id="s",
            _tool_call_raw_params={scoped_tool_cache_key("s", "c1"): given},
        )
        return SimpleNamespace(_client=SimpleNamespace(_handle=handle))

    full = {"text": "t", "cron": "0 9 * * *", "timezone": "Asia/Tokyo", "__purpose": "x"}
    partial = {"text": "t", "cron": "0 9 * * *"}
    assert open_calls.take_open_call(provider(full), "schedule", partial)  # the old, loose match
    assert not open_calls.take_open_call(provider(full), "schedule", partial, exact=True)
    same = {"text": "t", "cron": "0 9 * * *", "timezone": "Asia/Tokyo"}
    assert open_calls.take_open_call(provider(full), "schedule", same, exact=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "entry",
    [
        {"url": "http://[::1", "token": "secret://t"},
        {"url": "https://inbox.example:notaport", "token": "secret://t"},
        {"url": "https://inbox.example:99999", "token": "secret://t"},
        {"url": 7, "token": "secret://t"},
        {"path": 5, "account": "crew"},
        {"path": "wakes.db", "account": "crew", "extra": "x"},
        {"path": ["wakes.db"], "account": "crew"},
        "wakes.db",
        ["wakes.db"],
        None,
    ],
)
async def test_a_broken_setting_only_switches_schedules_off(
    entry: Any, home: Path, caplog: pytest.LogCaptureFixture
) -> None:
    orch = _orch()
    with caplog.at_level("WARNING", logger="kiro_crew.channel_host.wake_receiver"):
        await wake_receiver.start_chat_wakes(orch, entry)
    assert not hasattr(orch, "_wakes")
    assert "schedules are off" in caplog.text
    assert "inbox.example" not in caplog.text and "[::1" not in caplog.text
    assert chat_wakes.entry_error(entry)


@pytest.mark.asyncio
async def test_an_ambiguous_send_keeps_its_occurrence_for_the_next_fire(
    key: None, home: Path, chat: Chat
) -> None:
    wakes = await _wakes()
    try:
        made = await wakes.schedule(CHAT, "check", {"cron_expr": "* * * * *"}, follows=True)
        job = wakes.cron.get_job(made["id"])
        real = wakes._open
        wakes._open = lambda: _Refusing()  # type: ignore[method-assign]
        await wakes._fire(job)
        first = wakes.pending.row(job.id).pending
        wakes._open = real  # type: ignore[method-assign]
        job.last_run_ts = (job.last_run_ts or 0) - 600  # a later fire, in another minute
        await asyncio.wait_for(wakes._fire(job), default_timeout())
        assert [t["delivery_id"] for t in chat.taken] == [first]
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_late_turn_ends_its_pending_occurrence(
    key: None, home: Path, chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chat_wakes, "_WAIT_FLOOR_SECS", 0.2)  # flake-ok: the test's own bound
    chat.answer = NotNow("the session runs a turn")
    wakes = await _wakes()
    try:
        made = await wakes.schedule(CHAT, "check", {"cron_expr": "* * * * *"}, follows=True)
        job = wakes.cron.get_job(made["id"])
        job.timeout_secs = 1  # only this fire: the floor is all it waits
        await wakes._fire(job)
        assert wakes.pending.row(job.id).pending
        chat.answer = None
        wakes.reader.watch(CHAT, wakes.reader._boxes[CHAT])
        await async_wait_until(lambda: len(chat.taken) == 1)
        await async_wait_until(lambda: not wakes.pending.row(job.id).pending)
        assert wakes.pending.row(job.id).ended == chat.taken[0]["delivery_id"]
    finally:
        await wakes.stop()


@pytest.mark.parametrize(
    "url",
    [
        "https://inbox.example/?q=1",
        "https://inbox.example/#frag",
        "https://user@inbox.example/",
        "https:///nohost",
    ],
)
def test_the_setting_takes_only_urls_the_inbox_client_opens(url: str) -> None:
    assert chat_wakes.entry_error({"url": url, "token": "secret://t"})


def test_a_remote_inbox_is_opened_anew_each_time(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[object] = []

    def open_port(entry: dict[str, Any]) -> object:
        opened.append(object())
        return opened[-1]

    monkeypatch.setattr(inbox_worker, "_open", open_port)
    remote = build(_orch(), {"url": "https://inbox.example", "token": "secret://t"})
    assert remote._open() is not remote._open()
    local = build(_orch(), ENTRY)
    assert local._open() is local._open()
