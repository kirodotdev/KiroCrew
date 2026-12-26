"""The notification inbox rule, applied at the delivery sink behind the Smart notification setting.

With ``dashboard.smart_notification`` on, a note that waits on the
person (producer ``critical``, a protected channel, ``dnd_exempt``, or a channel the
user raised to ``critical``) is marked ``inbox: "waiting"`` and changes in no other way;
every other note is marked ``inbox: "held"`` and made passive, so it rings, banners,
pushes, counts and bridges nowhere. A note Do Not Disturb or a session mute silenced
keeps their mark alone. With Smart notification off nothing changes.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import MagicMock

import pytest
from real_dashboard_state import settle_notification_writes

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.sections_dashboard import FEATURE_PREVIEW_FLAGS, DashboardConfig
from kiro_crew.dashboard import state as dashboard_state
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.handlers.core_config_schema import _EDITABLE_CONFIG
from kiro_crew.dashboard.notification_coordinator import unread_count
from kiro_crew.dashboard.state import DashboardState, _ChatSlot
from kiro_crew.notifications import inbox
from kiro_crew.notifications.bridge import BridgeDispatcher
from kiro_crew.notifications.bus import (
    _RESERVED_NOTE_KEYS,
    NotificationBus,
    NotificationPayload,
)
from kiro_crew.notifications.dnd import DoNotDisturb

NOW = 1_800_000_000.0


class _RecordingSink:
    transport = "slack"

    def __init__(self) -> None:
        self.notes: list[dict[str, Any]] = []

    async def deliver(self, note):
        self.notes.append(note)


@pytest.fixture(autouse=True)
def _settle_writes():
    """Wait for queued notification appends before the conftest home pin is undone."""
    yield
    settle_notification_writes()


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.notifications.settings.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.notifications.dnd.config_dir", lambda: tmp_path)
    return tmp_path


def _snapshot(on: bool) -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    cfg.dashboard.smart_notification = on
    return cfg


@pytest.fixture
def smart(monkeypatch):
    """Turn Smart notification on or off in the live snapshot the delivery sink reads."""

    def _set(on: bool) -> None:
        cfg = _snapshot(on)
        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: cfg)

    return _set


def _state() -> DashboardState:
    state = DashboardState(
        sessions=MagicMock(count=0), crons=MagicMock(), lessons=MagicMock(), start_time=0.0
    )
    state.notification_dnd = DoNotDisturb(lambda: NOW)
    return state


def _publish(state: DashboardState, **over) -> dict:
    fields = dict(source="system", channel="system.cron", title="Job done", body="42 rows")
    fields.update(over)
    state.notification_bus.push(NotificationPayload(**fields))
    return state._notification_log[-1]


def _muted_session(state: DashboardState) -> str:
    slot = _ChatSlot("chat-1-100")
    slot.muted = True
    state._slots[slot.key] = slot
    return effective_session_key(slot)


async def _drained(pending) -> None:
    """Wait for the settle tasks a test started, bounded and named, never forever."""
    from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

    tasks = list(pending)
    try:
        await asyncio.wait_for(asyncio.gather(*tasks), FALLBACK_TIMEOUT_SECS)
    except asyncio.TimeoutError:
        raise AssertionError(
            f"{len(tasks)} member_message_notes settle task(s) never finished"
        ) from None


def test_the_setting_is_an_ordinary_key_default_off_and_editable():
    assert inbox.SETTING_KEY == "dashboard.smart_notification"
    assert DashboardConfig().smart_notification is False
    assert _EDITABLE_CONFIG[inbox.SETTING_KEY] == {"type": "bool"}
    assert "smart_notification" not in FEATURE_PREVIEW_FLAGS


def test_the_loader_reads_the_key(tmp_path, monkeypatch):
    (tmp_path / "config.json").write_text(
        json.dumps({"dashboard": {"smart_notification": True}}), encoding="utf-8"
    )
    monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: tmp_path)
    assert KiroCrewConfig.load().dashboard.smart_notification is True


class TestSettingOff:
    @pytest.mark.parametrize("snapshot", ["none", "off"])
    def test_a_note_is_delivered_unchanged(self, home, monkeypatch, snapshot):
        cfg = None if snapshot == "none" else _snapshot(False)
        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: cfg)
        state = _state()
        note = _publish(state)
        assert note == {
            "kind": "cron",
            "source": "system",
            "channel": "system.cron",
            "priority": "default",
            "title": "Job done",
            "body": "42 rows",
            "ts": note["ts"],
            "tag": f"ts:{note['ts']}",
        }
        stored = dashboard_state._notifications_path().read_text(encoding="utf-8")
        assert json.loads(stored.splitlines()[-1]) == note

    def test_meta_cannot_set_the_field(self, home, smart):
        smart(False)
        note = _publish(_state(), meta={"inbox": "waiting", "waits": True})
        assert "inbox" not in note and "waits" not in note

    @pytest.mark.parametrize(
        "over",
        [{"waits_on_person": True}, {"dnd_exempt": True}, {"priority": "critical"}],
        ids=["waits", "dnd-exempt", "critical"],
    )
    def test_a_note_that_waits_gains_only_its_mark_and_is_listed_once_on(self, home, smart, over):
        smart(False)
        state = _state()
        note = dict(_publish(state, **over))
        assert note.pop("waits") is True
        assert "inbox" not in note and "held_priority" not in note
        assert note["priority"] == over.get("priority", "default")
        smart(True)
        assert inbox.is_waiting(state._notification_log[-1])


class TestHeld:
    def test_a_routine_note_is_held_and_passive(self, home, smart):
        smart(True)
        state = _state()
        note = _publish(state)
        assert note["inbox"] == "held"
        assert note["priority"] == "passive"
        assert "silenced" not in note
        assert unread_count(state._notification_log) == 0
        stored = dashboard_state._notifications_path().read_text(encoding="utf-8")
        assert json.loads(stored.splitlines()[-1])["inbox"] == "held"

    def test_meta_cannot_forge_waiting(self, home, smart):
        smart(True)
        note = _publish(_state(), meta={"inbox": "waiting"})
        assert note["inbox"] == "held"

    def test_a_held_note_sends_no_web_push_and_a_waiting_one_does(self, home, smart):
        smart(True)
        state = _state()
        sent: list[dict] = []
        state._notification_coordinator._web_push_fanout = sent.append
        _publish(state, title="routine")
        _publish(state, title="urgent", priority="critical")
        assert [note["title"] for note in sent] == ["urgent"]

    def test_a_held_note_keeps_its_priority_for_its_expiry(self, home, smart):
        from kiro_crew.dashboard.state_parts.notification_log import (
            sweep_expired_notifications,
        )

        smart(True)
        state = _state()
        kept = _publish(
            state, title="kept", ttl=60
        )  # flake-ok: note data for the sweep, read at a fixed now, not a wait
        gone = _publish(
            state, title="gone", ttl=60, priority="passive"
        )  # flake-ok: note data for the sweep, read at a fixed now, not a wait
        assert (kept["priority"], kept["held_priority"]) == ("passive", "default")
        assert gone["held_priority"] == "passive"
        log = [dict(kept), dict(gone)]
        assert sweep_expired_notifications(log, now=1e12) == 1
        assert [note["title"] for note in log] == ["kept"]

    def test_meta_cannot_forge_the_held_priority(self, home, smart):
        smart(False)
        note = _publish(
            _state(), meta={"held_priority": "passive", "inbox": "held"}, ttl=60
        )  # flake-ok: note data for the sweep, read at a fixed now, not a wait
        assert "held_priority" not in note


class TestWaiting:
    @pytest.mark.parametrize(
        ("over", "priority"),
        [
            ({"channel": "system.approval", "priority": "default"}, "default"),
            ({"channel": "system.agent", "priority": "critical"}, "critical"),
            ({"channel": "system.agent", "dnd_exempt": True}, "default"),
        ],
        ids=["approval", "producer-critical", "dnd-exempt"],
    )
    def test_a_note_that_waits_keeps_its_priority(self, home, smart, over, priority):
        smart(True)
        state = _state()
        note = _publish(state, **over)
        assert note["inbox"] == "waiting"
        assert note["priority"] == priority
        assert unread_count(state._notification_log) == 1

    def test_a_channel_raised_to_critical_waits(self, home, smart):
        smart(True)
        state = _state()
        state.notification_channel_settings.update("system.cron", priority="critical")
        note = _publish(state)
        assert note["inbox"] == "waiting"
        assert note["priority"] == "critical"


class TestSilencedNotesKeepTheirMark:
    def test_a_note_dnd_silenced_keeps_its_mark_and_is_listed_uncounted(self, home, smart):
        smart(True)
        state = _state()
        state.notification_dnd.set_manual()
        note = _publish(state, waits_on_person=True)
        assert (note["silenced"], note["priority"], note["inbox"]) == (True, "passive", "waiting")
        assert "held_priority" not in note
        # Listed, so Do Not Disturb never loses it, and counted nowhere.
        assert unread_count(state._notification_log, on=True) == 0

    def test_a_note_a_session_mute_silenced_keeps_its_mark(self, home, smart):
        smart(True)
        state = _state()
        note = _publish(state, dnd_exempt=True, publisher_session=_muted_session(state))
        assert (note["silenced"], note["priority"], note["inbox"]) == (True, "passive", "waiting")

    @pytest.mark.parametrize("mute", ["session", "channel"])
    def test_a_note_on_a_channel_raised_to_critical_stays_listed_when_muted(
        self, home, smart, mute
    ):
        """The person raised the channel to critical: a mute silences the note (no
        alert, no count) but leaves it waiting, so it stays listed."""
        smart(True)
        state = _state()
        state.notification_channel_settings.update(
            "system.member", priority="critical", muted=(mute == "channel")
        )
        over = {"publisher_session": _muted_session(state)} if mute == "session" else {}
        note = _publish(state, channel="system.member", title="Ada", body="done", **over)
        assert (note["silenced"], note["priority"], note["inbox"]) == (True, "passive", "waiting")
        assert unread_count(state._notification_log, on=True) == 0


class TestKeyedReplacement:
    def test_a_same_priority_update_after_the_setting_is_turned_off_stays_quiet(self, home, smart):
        """Off, a held note is served with the priority it had before it was held, so a
        replacement at that same priority is quiet, not an increase."""
        smart(True)
        state = _state()
        first = _publish(state, key="build", title="first")
        assert (first["inbox"], first["priority"]) == ("held", "passive")
        smart(False)
        second = _publish(state, key="build", title="second")
        assert second.get("quiet") is True

    def test_a_held_replacement_is_quiet_and_held(self, home, smart):
        smart(True)
        state = _state()
        sent: list[dict] = []
        state._notification_coordinator._web_push_fanout = sent.append
        _publish(state, key="build", title="first")
        note = _publish(state, key="build", title="second")
        assert len(state._notification_log) == 1
        assert note["inbox"] == "held"
        assert note["priority"] == "passive"
        assert note["replaced"] is True and note["quiet"] is True
        assert sent == []

    def test_a_waiting_replacement_of_a_held_note_announces(self, home, smart):
        smart(True)
        state = _state()
        sent: list[dict] = []
        state._notification_coordinator._web_push_fanout = sent.append
        _publish(state, key="build", title="first")
        note = _publish(state, key="build", title="second", priority="critical")
        assert note["inbox"] == "waiting"
        assert "quiet" not in note
        assert [n["title"] for n in sent] == ["second"]


_CHOICE = "Which draft should I send?\n[OPTIONS: Short | Long]"


def _bot_reply(state: DashboardState, text: str) -> dict:
    """A Bot's DM reply note, through its own producer (``member_message_notes``)."""
    from kiro_crew.dashboard import member_message_notes
    from kiro_crew.members import DM_SLOT_MODE, member_slot_key

    slot_key = member_slot_key("ada")
    state.get_or_create_slot(slot_key, agent="Ada", mode=DM_SLOT_MODE)
    member_message_notes._publish(state, slot_key, text, {"slug": "ada", "name": "Ada"}, "Ada")
    note = state._notification_log[-1]
    assert note["channel"] == member_message_notes.MEMBER_CHANNEL
    assert note["member"] == {"slug": "ada", "name": "Ada"}
    return note


class TestBotMessages:
    """``system.member`` is passive by default; a reply that offers choices waits."""

    def test_a_reply_that_offers_choices_waits_and_announces(self, home, smart):
        smart(True)
        state = _state()
        sent: list[dict] = []
        state._notification_coordinator._web_push_fanout = sent.append
        note = _bot_reply(state, _CHOICE)
        assert (note["inbox"], note["priority"]) == ("waiting", "default")
        assert unread_count(state._notification_log) == 1
        assert sent == [note]

    def test_a_choice_inside_hidden_thinking_waits_on_no_one(self, home, smart):
        """Its chat draws no buttons for it, so there is nothing to answer."""
        text = "<thinking>\nPick one?\n[OPTIONS: Short | Long]\n</thinking>\nSent."
        for on in (True, False):
            smart(on)
            note = _bot_reply(_state(), text)
            assert note.get("inbox") == ("held" if on else None)

    def test_a_choice_stored_while_off_is_not_marked_as_waiting(self, home, smart):
        """Its chat lists the live choice itself: a mark here would list it twice once the
        setting is on, and bring back one answered before that."""
        smart(False)
        state = _state()
        note = _bot_reply(state, _CHOICE)
        assert note["offers_choices"] is True and "reply_ts" not in note
        assert inbox.WAITS_FIELD not in note and "inbox" not in note
        smart(True)
        assert not inbox.is_waiting(note)

    def test_a_choice_shares_the_desktop_alert_of_the_turn_that_offered_it(self, home, smart):
        from kiro_crew.dashboard import member_message_notes
        from kiro_crew.dashboard.notification_coordinator import native_notification_tag

        smart(True)
        state = _state()
        member = {"slug": "ada", "name": "Ada"}
        for reply, tag in ((_CHOICE, "kirocrew-chat-done:member-ada"), ("Sent.", None)):
            member_message_notes._publish(state, "member-ada", reply, member, "Ada", reply_ts="t1")
            note = state._notification_log[-1]
            assert (native_notification_tag(note) == tag) is (tag is not None)
        # Off, the note names no reply and keeps the tag it always had.
        smart(False)
        member_message_notes._publish(state, "member-ada", _CHOICE, member, "Ada", reply_ts="t2")
        assert "kirocrew-chat-done" not in native_notification_tag(state._notification_log[-1])

    def test_a_plain_reply_is_held_and_passive(self, home, smart):
        smart(True)
        state = _state()
        note = _bot_reply(state, "Sent.")
        assert (note["inbox"], note["priority"]) == ("held", "passive")

    @pytest.mark.parametrize("chosen", ["passive", "default"])
    def test_a_priority_the_person_set_for_the_channel_is_kept(self, home, smart, chosen):
        smart(True)
        state = _state()
        state.notification_channel_settings.update("system.member", priority=chosen)
        sent: list[dict] = []
        state._notification_coordinator._web_push_fanout = sent.append
        note = _bot_reply(state, _CHOICE)
        assert (note["inbox"], note["priority"]) == ("waiting", chosen)
        assert len(sent) == (1 if chosen == "default" else 0)

    def test_a_no_sound_waiting_note_keeps_no_sound(self, home, smart):
        smart(True)
        state = _state()
        state.notification_bus.push(
            NotificationPayload(
                source="system",
                channel="system.member",
                title="t",
                body="b",
                dnd_exempt=True,
                no_sound=True,
            )
        )
        note = state._notification_log[-1]
        assert (note["inbox"], note["priority"], note["no_sound"]) == ("waiting", "default", True)

    def test_a_producer_passive_on_a_default_channel_stays_passive(self, home, smart):
        smart(True)
        note = _publish(_state(), channel="system.agent", priority="passive", dnd_exempt=True)
        assert (note["inbox"], note["priority"]) == ("waiting", "passive")

    @pytest.mark.parametrize("channel", ["system.update", "system.apps"])
    def test_an_update_notice_that_waits_stays_quiet(self, home, smart, channel):
        """Its channel is quiet on purpose: it waits in the bell with no sound or banner."""
        smart(True)
        note = _publish(_state(), channel=channel, waits_on_person=True)
        assert (note["inbox"], note["priority"]) == ("waiting", "passive")
        assert "held_priority" not in note

    def test_a_raised_question_is_served_as_it_was_once_the_setting_is_off(self, home, smart):
        smart(True)
        note = _bot_reply(_state(), _CHOICE)
        (served,) = inbox.as_served([note], on=False)
        assert (note["priority"], served["priority"]) == ("default", "passive")
        assert not inbox.counts_unread(served, on=False)

    def test_with_smart_notification_off_the_reply_is_unchanged(self, home, smart):
        smart(False)
        note = _bot_reply(_state(), _CHOICE)
        assert note["priority"] == "passive"
        assert "inbox" not in note


class TestBridge:
    def test_a_held_note_never_routes_even_at_floor_all(self, monkeypatch, tmp_path):
        monkeypatch.setattr("kiro_crew.notifications.settings.config_dir", lambda: tmp_path)
        from kiro_crew.notifications.settings import ChannelSettings

        settings = ChannelSettings()
        settings.update("system.cron", deliver_to=["slack"], deliver_min_priority="all")
        dispatcher = BridgeDispatcher(settings=lambda: settings)
        note = {"ts": "t1", "channel": "system.cron", "priority": "passive", "title": "x"}
        assert dispatcher.routes({**note, "inbox": "held"}) == ()
        assert dispatcher.routes(note) == ("slack",)
        assert dispatcher.routes({**note, "priority": "critical", "inbox": "waiting"}) == ("slack",)

    @pytest.mark.asyncio
    async def test_the_gateway_bridges_a_waiting_note_and_not_a_held_one(self, home, smart):
        smart(True)
        state = _state()
        state.notification_channel_settings.update(
            "system.cron", deliver_to=["slack"], deliver_min_priority="all"
        )
        sink = _RecordingSink()
        state.notification_bridge.register_sink(sink)
        _publish(state, title="routine")
        _publish(state, title="urgent", priority="critical")
        await state.notification_bridge.drain()
        assert [n["title"] for n in sink.notes] == ["urgent"]


def test_the_field_is_reserved_on_the_bus():
    assert inbox.INBOX_FIELD in _RESERVED_NOTE_KEYS
    seen: list[dict] = []
    bus = NotificationBus(sink=seen.append)
    bus.push(
        NotificationPayload(
            source="app:demo", channel="system.agent", title="t", body="", meta={"inbox": "held"}
        )
    )
    assert "inbox" not in seen[0]


class TestSettingRead:
    def test_on_and_off(self, smart):
        smart(True)
        assert inbox.enabled() is True
        smart(False)
        assert inbox.enabled() is False

    def test_no_snapshot_is_off_without_loading_the_config(self, monkeypatch):
        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: None)
        loads: list[bool] = []

        def _load(*_a, **_k):
            # Recorded, not raised: the shared reader swallows any exception as "off".
            loads.append(True)
            return _snapshot(True)

        monkeypatch.setattr("kiro_crew.config.loader.KiroCrewConfig.load", _load)
        assert inbox.enabled() is False
        assert loads == []

    def test_an_unreadable_config_is_off(self, monkeypatch):
        class _Broken:
            @property
            def dashboard(self):
                raise OSError("torn read")

        broken = _Broken()
        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: broken)
        assert inbox.enabled() is False

    def test_an_lts_build_keeps_the_setting(self, monkeypatch, smart):
        # An ordinary setting, not a Feature Preview: an LTS build does not turn it off.
        smart(True)
        monkeypatch.setattr("kiro_crew.edition.EDITION", "lts")
        assert inbox.enabled() is True

    def test_off_the_loop_it_reads_the_file_without_a_snapshot(self, monkeypatch):
        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: None)
        monkeypatch.setattr(
            "kiro_crew.config.loader.KiroCrewConfig.load", lambda *a, **k: _snapshot(True)
        )
        assert inbox.enabled_off_loop() is True


def test_find_ui_finds_the_setting_under_notifications():
    from kiro_crew import ui_index

    found = ui_index.find_ui("smart notification", "en")
    assert any(r["id"] == "setting:notifications.smart-notification" for r in found["results"])


class TestOneWaitOnce:
    """A Bot's ``[OPTIONS:]`` reply note names the reply it was cut from."""

    def test_the_note_names_its_reply_only_with_smart_notification_on(self, home, smart):
        from kiro_crew.dashboard import member_message_notes

        for on in (True, False):
            smart(on)
            state = _state()
            member_message_notes._publish(
                state,
                "member-ada",
                _CHOICE,
                {"slug": "ada", "name": "Ada"},
                "Ada",
                reply_ts="2026-12-22T07:37:41.768396+00:00",
            )
            note = state._notification_log[-1]
            if on:
                assert note["reply_ts"] == "2026-12-22T07:37:41.768396+00:00"
            else:
                assert "reply_ts" not in note

    @pytest.mark.asyncio
    async def test_a_newer_reply_reads_the_note_an_earlier_one_left_waiting(self, home, smart):

        from kiro_crew.dashboard import member_message_notes

        smart(True)
        state = _state()
        member = {"slug": "ada", "name": "Ada"}
        member_message_notes._publish(state, "member-ada", _CHOICE, member, "Ada", reply_ts="t1")
        first = state._notification_log[-1]
        member_message_notes._publish(
            state, "member-ada", "Green it is.", member, "Ada", reply_ts="t2"
        )
        newest = state._notification_log[-1]
        await _drained(member_message_notes._pending)
        assert first["acked"] is True
        assert not newest.get("acked")
        # Marked unread by the person, it stays unread at the Bot's next reply.
        assert await state.unack_notification(first["ts"])
        member_message_notes._publish(state, "member-ada", "Done.", member, "Ada", reply_ts="t3")
        await _drained(member_message_notes._pending)
        assert first["acked"] is False

    @pytest.mark.asyncio
    async def test_a_newer_reply_whose_settle_cannot_be_saved_announces_nothing(
        self, home, smart, monkeypatch
    ):
        """Persist before publish: when the write fails the earlier note stays unread in
        memory and no device is told it was read."""
        from kiro_crew.dashboard import member_message_notes

        smart(True)
        state = _state()
        member = {"slug": "ada", "name": "Ada"}
        member_message_notes._publish(state, "member-ada", _CHOICE, member, "Ada", reply_ts="t1")
        first = state._notification_log[-1]
        sent: list[str] = []
        monkeypatch.setattr(state, "broadcast_ws", lambda kind, data: sent.append(kind))

        from kiro_crew.dashboard.state_parts.dashboard_services import _notifications_for

        monkeypatch.setattr(_notifications_for(state), "_rewrite_all", lambda rows: False)
        member_message_notes._publish(
            state, "member-ada", "Green it is.", member, "Ada", reply_ts="t2"
        )
        await _drained(member_message_notes._pending)
        assert not first.get("acked")
        assert "notification_ack" not in sent

    @pytest.mark.asyncio
    async def test_a_late_note_never_reads_the_note_of_a_newer_reply(self, home, smart):
        from kiro_crew.dashboard import member_message_notes

        smart(True)
        state = _state()
        member = {"slug": "ada", "name": "Ada"}
        member_message_notes._publish(state, "member-ada", _CHOICE, member, "Ada", reply_ts="t2")
        newer = state._notification_log[-1]
        # The earlier reply's lookups finished last: its note lands after the newer one.
        member_message_notes._publish(state, "member-ada", _CHOICE, member, "Ada", reply_ts="t1")
        await _drained(member_message_notes._pending)
        assert not newer.get("acked")

    @pytest.mark.parametrize(
        "answer",
        [
            ("user", "Green", "msg msg-u", None),
            # The row a follow-up note chip writes: the person's pick, with no turn.
            ("inject", "Green", "reconcile-note", {"optionAction": "note"}),
        ],
        ids=["message", "note_chip"],
    )
    def test_a_reply_the_thread_moved_past_is_published_held(self, home, smart, answer):
        from kiro_crew.dashboard import member_message_notes
        from kiro_crew.dashboard.state import SlotOrigin

        smart(True)
        state = _state()
        slot = state.get_or_create_slot("chat-ada", origin=SlotOrigin.USER)
        slot.append("assistant", _CHOICE, "msg msg-a")
        reply_ts = slot.messages[-1]["ts"]
        role, content, cls, meta = answer
        slot.append(role, content, cls, meta=meta)
        member = {"slug": "ada", "name": "Ada"}
        member_message_notes._publish(state, "chat-ada", _CHOICE, member, "Ada", reply_ts=reply_ts)
        note = state._notification_log[-1]
        # Answered before its note was published: it waits on no one.
        assert note.get("inbox") != "waiting" and not note.get("offers_choices")

    def test_a_thread_whose_window_is_not_loaded_is_not_read_on_the_loop(
        self, home, smart, monkeypatch
    ):
        from kiro_crew.dashboard import member_message_notes
        from kiro_crew.dashboard.state import SlotOrigin

        smart(True)
        state = _state()
        slot = state.get_or_create_slot("chat-ada", origin=SlotOrigin.USER)

        def _no_load(*_a, **_k):
            raise AssertionError("the publish loaded the transcript window")

        monkeypatch.setattr(type(slot), "load_window", _no_load)
        slot._lazy_window = object()
        member = {"slug": "ada", "name": "Ada"}
        member_message_notes._publish(state, "chat-ada", _CHOICE, member, "Ada", reply_ts="t1")
        assert state._notification_log[-1]["inbox"] == "waiting"

    @pytest.mark.asyncio
    async def test_a_newer_reply_leaves_an_earlier_reply_that_offered_no_choice_unread(
        self, home, smart
    ):

        from kiro_crew.dashboard import member_message_notes

        smart(True)
        state = _state()
        state.notification_channel_settings.update("system.member", priority="critical")
        member = {"slug": "ada", "name": "Ada"}
        member_message_notes._publish(state, "member-ada", "Sent.", member, "Ada", reply_ts="t1")
        first = state._notification_log[-1]
        assert first["inbox"] == "waiting"
        member_message_notes._publish(
            state, "member-ada", "Done too.", member, "Ada", reply_ts="t2"
        )
        await _drained(member_message_notes._pending)
        assert not first.get("acked")

    @pytest.mark.asyncio
    async def test_a_reply_longer_than_the_body_cap_is_still_settled_by_a_newer_one(
        self, home, smart
    ):

        from kiro_crew.dashboard import member_message_notes

        smart(True)
        state = _state()
        member = {"slug": "ada", "name": "Ada"}
        # The [OPTIONS:] line falls past the stored body's cap, so the stored body
        # does not show it; the publisher recorded it from the whole reply.
        long_reply = "x" * 25_000 + "\n[OPTIONS: Short | Long]"
        member_message_notes._publish(state, "member-ada", long_reply, member, "Ada", reply_ts="t1")
        first = state._notification_log[-1]
        assert "[OPTIONS:" not in first["body"]
        assert first["offers_choices"] is True
        member_message_notes._publish(
            state, "member-ada", "Short it is.", member, "Ada", reply_ts="t2"
        )
        await _drained(member_message_notes._pending)
        assert first["acked"] is True

    def test_meta_cannot_forge_offered_choices(self, home, smart):
        smart(True)
        note = _publish(_state(), meta={"offers_choices": True})
        assert "offers_choices" not in note

    def test_meta_cannot_forge_the_reply(self, home, smart):
        smart(True)
        note = _publish(_state(), meta={"reply_ts": "t1"})
        assert "reply_ts" not in note
