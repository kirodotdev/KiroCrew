"""The notification store's ring while the Smart notification setting is on.

The store keeps 200 notes. With Smart notification on, a note that does not wait on the
person (stamped ``held``, or stored with no ``inbox`` field) leaves the ring before
any note stamped ``waiting``, in memory, in the file trim, in a rewrite and at load;
only when every note waits does the oldest waiting one leave. With Smart notification off
the oldest note leaves first, whatever it is. Clear all and Mark all read act only
on the notes the dashboard lists: with Smart notification on, the waiting ones.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner
from real_dashboard_state import settle_notification_writes

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import state as dashboard_state
from kiro_crew.dashboard.handlers import messaging
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.dashboard.state_parts import notification_log
from kiro_crew.notifications import inbox
from kiro_crew.testing.wait import async_wait_until, await_until, until_parked

CAP = notification_log._MAX_PERSISTED_NOTIFICATIONS


@pytest.fixture(autouse=True)
def _settle_writes():
    yield
    settle_notification_writes()


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.notifications.settings.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.notifications.dnd.config_dir", lambda: tmp_path)
    return tmp_path


@pytest.fixture
def smart(monkeypatch):
    """Turn Smart notification on or off in the live snapshot every reader of it reads."""

    def _set(on: bool) -> None:
        cfg = KiroCrewConfig()
        cfg.dashboard.smart_notification = on
        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: cfg)

    return _set


def _state() -> DashboardState:
    return DashboardState(
        sessions=MagicMock(count=0), crons=MagicMock(), lessons=MagicMock(), start_time=0.0
    )


def _row(ts: int, inbox_value: str | None) -> dict[str, Any]:
    row: dict[str, Any] = {"ts": f"{ts:06d}", "kind": "cron", "title": f"n{ts}", "body": "b"}
    if inbox_value is not None:
        row["inbox"] = inbox_value
    return row


class TestKeptInRing:
    def test_smart_notification_on_evicts_what_does_not_wait_first(self):
        notes = [_row(0, "waiting"), _row(1, "held"), _row(2, None), _row(3, "held")]
        assert inbox.kept_in_ring(notes, 2, on=True) == [0, 3]

    def test_smart_notification_on_evicts_the_oldest_waiting_only_when_all_wait(self):
        notes = [_row(0, "waiting"), _row(1, "waiting"), _row(2, "held")]
        assert inbox.kept_in_ring(notes, 1, on=True) == [1]

    def test_smart_notification_off_evicts_the_oldest(self):
        notes = [_row(0, "waiting"), _row(1, "held"), _row(2, "held")]
        assert inbox.kept_in_ring(notes, 2, on=False) == [1, 2]

    def test_a_ring_under_its_cap_keeps_everything(self):
        assert inbox.kept_in_ring([_row(0, "held")], 1, on=True) == [0]

    def test_the_unread_rule_gives_every_case_of_the_shared_table(self):
        """The dashboard's ``noteCountsUnread`` must give the same cases."""

        table = Path(__file__).parent / "fixtures" / "inbox_unread_cases.json"
        for case in json.loads(table.read_text(encoding="utf-8"))["cases"]:
            assert inbox.counts_unread(case["note"], on=case["on"]) is case["unread"], case["name"]

    def test_the_ring_order_gives_every_case_of_the_shared_table(self):
        """The dashboard's ``ringGone`` must give the same cases (``notificationsSlice``)."""

        table = Path(__file__).parent / "fixtures" / "inbox_ring_cases.json"
        for case in json.loads(table.read_text(encoding="utf-8"))["cases"]:
            kept = inbox.kept_in_ring(case["notes"], case["cap"], on=case["on"])
            assert kept == case["kept"], case["name"]


class TestKeptNow:
    """The serving loop's trims, before and after the config watcher has a snapshot."""

    NOTES = [_row(0, "waiting"), _row(1, "held"), _row(2, "held"), _row(3, "held")]

    def test_before_the_setting_is_known_it_keeps_what_either_rule_keeps(self, monkeypatch):
        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: None)
        assert inbox.kept_now(self.NOTES, 2) == [0, 2, 3]

    @pytest.mark.parametrize(("on", "kept"), [(True, [0, 3]), (False, [2, 3])])
    def test_once_it_is_known_it_keeps_what_that_rule_keeps(self, smart, on, kept):
        smart(on)
        assert inbox.kept_now(self.NOTES, 2) == kept

    def test_a_note_delivered_while_the_gateway_starts_drops_no_waiting_note(
        self, home, monkeypatch
    ):
        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: None)
        state = _state()
        state._notification_log = [_row(0, "waiting")] + [_row(i, "held") for i in range(1, CAP)]
        state._deliver_note({"ts": "900000", "kind": "cron", "title": "at boot"})
        assert state._notification_log[0]["ts"] == "000000"
        assert state._notification_log[-1]["ts"] == "900000"


class TestMemoryRing:
    @staticmethod
    def _fill(state: DashboardState) -> None:
        state._deliver_note({"ts": "000000", "kind": "cron", "title": "w", "priority": "critical"})
        for index in range(1, CAP + 5):
            state._deliver_note({"ts": f"{index:06d}", "kind": "cron", "title": f"h{index}"})

    def test_smart_notification_on_keeps_the_oldest_waiting_note(self, home, smart):
        smart(True)
        state = _state()
        self._fill(state)
        log = state._notification_log
        assert len(log) == CAP
        assert log[0]["ts"] == "000000" and log[0]["inbox"] == "waiting"
        assert all(note["inbox"] == "held" for note in log[1:])
        # The held notes left oldest first.
        assert log[1]["ts"] == f"{6:06d}"

    def test_smart_notification_off_evicts_it_as_before(self, home, smart):
        smart(False)
        state = _state()
        self._fill(state)
        assert len(state._notification_log) == CAP
        assert state._notification_log[0]["ts"] == f"{5:06d}"

    @pytest.mark.asyncio
    async def test_a_setting_changed_during_a_keyed_write_evicts_one_note_from_both(
        self, home, smart, monkeypatch
    ):
        """The write chose its rows with the setting on; turned off before it lands, memory
        still lets go of the note the file did, so a restart brings nothing back."""
        import threading

        from kiro_crew.dashboard.state_parts.dashboard_services import _notifications_for

        smart(True)
        state = _state()
        state._notification_log = [_row(0, "waiting")] + [_row(i, "held") for i in range(1, CAP)]
        coordinator = _notifications_for(state)
        rewrite = coordinator._rewrite_all
        writing, finish = threading.Event(), threading.Event()

        def _slow(rows):
            writing.set()
            assert finish.wait(30)
            return rewrite(rows)

        monkeypatch.setattr(coordinator, "_rewrite_all", _slow)
        state._deliver_note(
            {"ts": "900000", "kind": "cron", "title": "k", "source": "system", "key": "k1"}
        )
        try:
            await async_wait_until(writing.is_set)
            smart(False)
        finally:
            finish.set()
        await async_wait_until(lambda: state._notification_log[-1]["ts"] == "900000")
        stored = dashboard_state._notifications_path().read_text(encoding="utf-8")
        on_disk = [json.loads(line)["ts"] for line in stored.splitlines() if line.strip()]
        assert [note["ts"] for note in state._notification_log] == on_disk
        assert "000000" in on_disk and "000001" not in on_disk


class TestFeedbackRing:
    @pytest.mark.asyncio
    async def test_a_note_delivered_during_an_answer_write_is_trimmed_once_it_lands(
        self, home, smart, monkeypatch
    ):
        """An answer is a keyed write: the ring is held past the cap while its rows are
        written, and trimmed back to the cap once memory agrees."""
        import threading

        from kiro_crew.dashboard.state_parts.dashboard_services import _notifications_for

        smart(True)
        state = _state()
        state._notification_log = [_row(index, "held") for index in range(CAP)]
        target = state._notification_log[10]
        target.update(kind="agent", source="system", channel="system.member", learn_bot="builder")
        coordinator = _notifications_for(state)
        rewrite = coordinator._rewrite_all
        writing, finish = threading.Event(), threading.Event()

        def _slow(rows):
            writing.set()
            assert finish.wait(30)
            return rewrite(rows)

        monkeypatch.setattr(coordinator, "_rewrite_all", _slow)
        answer = asyncio.create_task(coordinator.set_feedback(state, target["ts"], "later"))
        try:
            await async_wait_until(writing.is_set)
            state._deliver_note(
                {"ts": "900000", "kind": "cron", "title": "after", "source": "system"}
            )
            assert len(state._notification_log) == CAP + 1
        finally:
            finish.set()
        assert await answer is True
        await asyncio.to_thread(settle_notification_writes)

        stored = [
            json.loads(line)
            for line in dashboard_state._notifications_path()
            .read_text(encoding="utf-8")
            .splitlines()
            if line.strip()
        ]
        assert len(state._notification_log) == CAP
        assert state._notification_log[-1]["ts"] == "900000"
        assert target["feedback"] == "later"
        assert next(note for note in stored if note["ts"] == target["ts"])["feedback"] == "later"


class TestFile:
    @staticmethod
    def _write(home, rows: list[dict[str, Any]]) -> None:
        path = dashboard_state._notifications_path()
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

    def test_the_load_keeps_a_waiting_note_past_the_cap(self, home, smart):
        smart(True)
        self._write(home, [_row(0, "waiting")] + [_row(i, "held") for i in range(1, CAP + 3)])
        loaded = notification_log._load_notifications()
        assert len(loaded) == CAP
        assert loaded[0]["ts"] == "000000"

    def test_the_load_with_smart_notification_off_drops_it(self, home, smart):
        smart(False)
        self._write(home, [_row(0, "waiting")] + [_row(i, "held") for i in range(1, CAP + 3)])
        loaded = notification_log._load_notifications()
        assert loaded[0]["ts"] != "000000"

    def test_the_boot_load_reads_no_config_file_and_keeps_what_either_rule_keeps(
        self, home, monkeypatch
    ):
        """Before the watcher has a snapshot the load is on the event loop: no config read."""
        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: None)

        def _refuse(*_a, **_k):
            raise AssertionError("the boot load read the config file")

        monkeypatch.setattr(KiroCrewConfig, "load", classmethod(_refuse))
        self._write(home, [_row(0, "waiting")] + [_row(i, "held") for i in range(1, CAP + 3)])
        loaded = notification_log._load_notifications()
        # The waiting note (the on rule) and the newest CAP (the off rule) are both kept.
        assert loaded[0]["ts"] == "000000" and len(loaded) == CAP + 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("on", [False, True])
    async def test_the_boot_load_is_held_to_one_rule_once_the_setting_is_known(
        self, home, smart, monkeypatch, on
    ):
        """With the setting off, the log is main's newest CAP again; with it on, the
        waiting note stays. The config watcher's own task does it, not the boot path."""
        from kiro_crew.config import live
        from kiro_crew.dashboard.server import _kick_config_watch

        self._write(home, [_row(0, "waiting")] + [_row(i, "held") for i in range(1, CAP + 3)])
        with monkeypatch.context() as mp:
            mp.setattr("kiro_crew.config.live.snapshot", lambda: None)
            loaded = notification_log._load_notifications()
        assert len(loaded) == CAP + 1
        smart(on)
        state = _state()
        state._notification_log = loaded
        watcher = live.ConfigWatch()
        monkeypatch.setattr(watcher, "start", AsyncMock())
        monkeypatch.setattr(live, "watch", lambda: watcher)
        _kick_config_watch(web.Application(), state)
        assert len(loaded) == CAP + 1
        await await_until(
            asyncio.gather(*state._background_tasks), what="the background tasks finishing"
        )
        assert len(loaded) == CAP
        assert (loaded[0]["ts"] == "000000") is on
        if not on:
            assert [n["ts"] for n in loaded] == [f"{i:06d}" for i in range(3, CAP + 3)]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("was_on", [True, False])
    async def test_a_restart_after_the_setting_changed_keeps_the_notes_that_were_listed(
        self, home, smart, monkeypatch, was_on
    ):
        """The file holds rows memory evicted; the change trims it by the rule they were
        evicted by, so the other rule finds nothing to choose between."""
        from kiro_crew.config import live
        from kiro_crew.dashboard.server import _kick_config_watch, _register_config_watch

        watcher = live.ConfigWatch()
        monkeypatch.setattr(watcher, "start", AsyncMock())
        monkeypatch.setattr(live, "watch", lambda: watcher)
        self._write(home, [_row(0, "waiting")])
        smart(was_on)
        state = _state()
        for index in range(1, CAP + 1):
            state._deliver_note({"ts": f"{index:06d}", "kind": "cron", "title": f"h{index}"})
        listed = [note["ts"] for note in state._notification_log]
        assert (listed[0] == "000000") is was_on and len(listed) == CAP

        app = web.Application()
        _register_config_watch(app, state, None)
        applier = {sub.name: sub for sub in app["config_watch_subscriptions"]}
        old, new = KiroCrewConfig(), KiroCrewConfig()
        old.dashboard.smart_notification, new.dashboard.smart_notification = was_on, not was_on
        smart(not was_on)
        changed = frozenset({"dashboard.smart_notification"})
        applier["dashboard.smart_notification"].callback()(live.ConfigChange(old, new, changed))
        settle_notification_writes()

        with monkeypatch.context() as mp:
            mp.setattr("kiro_crew.config.live.snapshot", lambda: None)
            restarted = _state()
        _kick_config_watch(web.Application(), restarted)
        await await_until(
            asyncio.gather(*restarted._background_tasks), what="the background tasks finishing"
        )
        assert [note["ts"] for note in restarted._notification_log] == listed

    @pytest.mark.parametrize("stamp", [None, "held"])
    def test_the_boot_load_of_notes_no_rule_tells_apart_keeps_mains_newest_cap(
        self, home, monkeypatch, stamp
    ):
        """With no waiting note (never stamped, or all held) both rules keep the same
        rows, so the boot load keeps exactly the newest CAP, as it did before."""
        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: None)
        rows = [_row(i, stamp) for i in range(CAP + 3)]
        self._write(home, rows)
        loaded = [note["ts"] for note in notification_log._load_notifications()]
        assert loaded == [row["ts"] for row in rows[-CAP:]]

    def test_the_rewrite_keeps_a_waiting_note_past_the_cap(self, home, smart):
        smart(True)
        rows = [_row(0, "waiting")] + [_row(i, None) for i in range(1, CAP + 3)]
        assert notification_log._rewrite_notifications(rows)
        lines = dashboard_state._notifications_path().read_text(encoding="utf-8").splitlines()
        assert len(lines) == CAP
        assert json.loads(lines[0])["ts"] == "000000"

    def test_the_file_trim_keeps_a_waiting_note_past_the_cap(self, home, smart):
        smart(True)
        rows = [_row(0, "waiting")] + [_row(i, "held") for i in range(1, 2 * CAP + 2)]
        self._write(home, rows)
        notification_log._maybe_trim_notifications(dashboard_state._notifications_path())
        lines = dashboard_state._notifications_path().read_text(encoding="utf-8").splitlines()
        assert len(lines) == CAP
        assert json.loads(lines[0])["ts"] == "000000"
        assert json.loads(lines[-1])["ts"] == f"{2 * CAP + 1:06d}"

    def test_the_file_trim_with_smart_notification_off_drops_it(self, home, smart):
        smart(False)
        rows = [_row(0, "waiting")] + [_row(i, "held") for i in range(1, 2 * CAP + 2)]
        self._write(home, rows)
        notification_log._maybe_trim_notifications(dashboard_state._notifications_path())
        lines = dashboard_state._notifications_path().read_text(encoding="utf-8").splitlines()
        assert json.loads(lines[0])["ts"] != "000000"


def _app(state: DashboardState) -> web.Application:
    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/notifications/clear", messaging.api_notifications_clear)
    app.router.add_post("/api/notifications/ack-all", messaging.api_notifications_ack_all)
    app.router.add_post("/api/notifications/ack", messaging.api_notification_ack)
    app.router.add_post("/api/notifications/unack", messaging.api_notification_unack)
    app.router.add_delete("/api/notifications", messaging.api_notification_delete)
    app.router.add_get("/api/notifications", messaging.api_notifications)
    return app


def _two_notes(state: DashboardState) -> None:
    state._deliver_note({"ts": "1", "kind": "cron", "title": "waits", "priority": "critical"})
    state._deliver_note({"ts": "2", "kind": "cron", "title": "noise"})


_BULK_CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "inbox_bulk_listed_cases.json").read_text(
        encoding="utf-8"
    )
)["cases"]


class TestFeedActions:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("action", ["clear", "ack-all"])
    @pytest.mark.parametrize(
        "case", [c for c in _BULK_CASES if "caller" not in c], ids=lambda case: case["name"]
    )
    async def test_a_bulk_action_acts_on_what_the_request_names(self, home, smart, action, case):
        smart(True)
        state = _state()
        _two_notes(state)
        for note in state._notification_log:
            note["acked"] = note["ts"] in case.get("acked_before", [])
        # Delivered after the press and before the gateway handles the request.
        state._deliver_note({"ts": "3", "kind": "cron", "title": "new", "priority": "critical"})
        smart(case["gateway_on"])
        body = {} if case["listed"] is None else {"json": {"listed": case["listed"]}}
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post(f"/api/notifications/{action}", **body)
            assert resp.status == 200, await resp.text()
            answer = await resp.json()
        rows = {note["ts"]: note for note in state._notification_log}
        if action == "clear":
            assert answer.get("cleared") == case["cleared"], case["name"]
            assert sorted(rows) == case["left"], case["name"]
            stored = dashboard_state._notifications_path().read_text(encoding="utf-8")
            assert sorted(json.loads(line)["ts"] for line in stored.splitlines()) == case["left"]
        else:
            assert answer.get("acked") == case["acked"], case["name"]
            unread = sorted(ts for ts, note in rows.items() if not note.get("acked"))
            assert unread == case["unread"], case["name"]
            if case["listed"] is not None:
                # The listed notes it still holds unread, the ones the caller puts back.
                still = [ts for ts in case["listed"] if ts in case["unread"]]
                assert sorted(answer["unread"]) == still, case["name"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("action", ["clear", "ack-all"])
    async def test_a_note_delivered_while_a_listed_action_waits_is_left_as_it_arrived(
        self, home, smart, monkeypatch, action
    ):
        smart(True)
        state = _state()
        _two_notes(state)
        name = (
            "clear_visible_notifications"
            if action == "clear"
            else "acknowledge_visible_notifications"
        )
        original = getattr(state, name)

        async def _late(*args, **kwargs):
            # The action waited for the writer; a waiting note landed meanwhile.
            state._deliver_note({"ts": "3", "kind": "cron", "title": "new", "priority": "critical"})
            return await original(*args, **kwargs)

        monkeypatch.setattr(state, name, _late)
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post(f"/api/notifications/{action}", json={"listed": ["1"]})
            assert resp.status == 200
        late = next(note for note in state._notification_log if note["ts"] == "3")
        assert not late.get("acked")

    @pytest.mark.asyncio
    async def test_a_note_delivered_while_the_read_state_is_written_evicts_what_was_read(
        self, home, smart, monkeypatch
    ):
        """The ring is full of waiting notes and Mark all read is being saved: the note
        that lands meanwhile waits for that read state before the ring lets one go."""
        import threading

        from kiro_crew.dashboard.state_parts.dashboard_services import _notifications_for

        smart(True)
        state = _state()
        for index in range(CAP):
            state._deliver_note(
                {"ts": f"{index:06d}", "kind": "cron", "title": "w", "priority": "critical"}
            )
        settle_notification_writes()
        keep, coordinator = "000000", _notifications_for(state)
        writing, finish = threading.Event(), threading.Event()
        rewrite = coordinator._rewrite_all

        def _slow(rows):
            writing.set()
            assert finish.wait(30)
            return rewrite(rows)

        monkeypatch.setattr(coordinator, "_rewrite_all", _slow)
        reading = asyncio.create_task(
            state.acknowledge_visible_notifications(lambda note: note["ts"] == keep)
        )
        try:
            await async_wait_until(writing.is_set)
            state._deliver_note(
                {"ts": "999999", "kind": "cron", "title": "new", "priority": "critical"}
            )
        finally:
            finish.set()
        assert await reading
        held = {note["ts"] for note in state._notification_log}
        # The oldest unread wait stays; a note just marked read left in its place.
        assert len(held) == CAP and {keep, "999999"} <= held and "000001" not in held

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("method", "path", "read_before"),
        [
            ("DELETE", "/api/notifications", False),
            ("POST", "/api/notifications/ack", False),
            ("POST", "/api/notifications/unack", True),
        ],
    )
    async def test_a_single_note_change_that_cannot_be_saved_says_so_and_changes_nothing(
        self, home, smart, monkeypatch, method, path, read_before
    ):
        """Done, Take off the list and Mark unread in the bell."""
        from kiro_crew.dashboard.state_parts.dashboard_services import _notifications_for

        smart(True)
        state = _state()
        _two_notes(state)
        state._notification_log[0]["acked"] = read_before
        before = [dict(note) for note in state._notification_log]
        sent: list = []
        monkeypatch.setattr(state, "broadcast_ws", lambda kind, data: sent.append(kind))
        coordinator = _notifications_for(state)
        written = coordinator._rewrite_all
        monkeypatch.setattr(coordinator, "_rewrite_all", lambda rows: False)
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.request(method, path, json={"ts": "1"})
            assert resp.status == 500
            assert (await resp.json())["code"] == "persist_failed"
            assert state._notification_log == before and sent == []
            # A stamp no note has was never a change, so it is not a failed one.
            resp = await client.request(method, path, json={"ts": "gone"})
            assert (resp.status, await resp.json()) == (200, {"ok": False})
            # Once the file can be written the same request lands.
            monkeypatch.setattr(coordinator, "_rewrite_all", written)
            resp = await client.request(method, path, json={"ts": "1"})
            assert (resp.status, await resp.json()) == (200, {"ok": True})
        assert state._notification_log != before and len(sent) == 1

    @pytest.mark.asyncio
    async def test_a_stored_stamp_that_is_not_text_is_served_and_changed_as_text(self, home, smart):
        """A restored snapshot can carry a number, and a damaged row anything or nothing: every
        request names a note by the text it was served, and no row blocks a change to another."""
        smart(True)
        rows = [
            {"kind": "agent", "title": "t", "body": "b", "ts": ts, "priority": "critical"}
            for ts in (1700000000.5, ["x" * 70], None, "3")
        ]
        dashboard_state._notifications_path().write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
        )
        state = _state()
        served = [note["ts"] for note in state._notification_log]
        assert served == ["1700000000.5", str(["x" * 70]), None, "3"]
        named = [ts for ts in served if ts]
        async with TestClient(TestServer(_app(state))) as client:
            for action, acked in (("ack", True), ("unack", False)):
                resp = await client.post(f"/api/notifications/{action}", json={"ts": served[0]})
                assert (resp.status, await resp.json()) == (200, {"ok": True})
                assert bool(state._notification_log[0]["acked"]) is acked
            # The list names what it shows, a row with no stamp included.
            for action, answer in (("ack-all", "acked"), ("clear", "cleared")):
                resp = await client.post(f"/api/notifications/{action}", json={"listed": served})
                assert sorted((await resp.json())[answer]) == sorted(named)
        assert [note["ts"] for note in state._notification_log] == [None]

    @pytest.mark.asyncio
    async def test_a_note_marked_read_is_still_the_row_its_snapshot_holds(self, home):
        """Marking a note read rewrites the file. A snapshot merged again must find that row,
        or it brings the note back unread: a stamp that was a number stays one on disk."""
        from kiro_crew.snapshot_merge import _notification_key

        path = dashboard_state._notifications_path()
        row = {"kind": "agent", "title": "t", "body": "b", "ts": 1700000000.5}
        path.write_text(json.dumps(row) + "\n", encoding="utf-8")
        in_snapshot = _notification_key(path.read_bytes(), path)
        state = _state()
        assert await state.ack_notification("1700000000.5")
        assert json.loads(path.read_text(encoding="utf-8"))["acked"] is True
        assert _notification_key(path.read_bytes(), path) == in_snapshot
        assert [note["ts"] for note in _state()._notification_log] == ["1700000000.5"]

    @pytest.mark.asyncio
    async def test_a_listed_mark_all_read_that_cannot_be_saved_says_so(
        self, home, smart, monkeypatch
    ):
        smart(True)
        state = _state()
        _two_notes(state)
        sent: list = []
        monkeypatch.setattr(state, "broadcast_ws", lambda kind, data: sent.append(kind))

        from kiro_crew.dashboard.state_parts.dashboard_services import _notifications_for

        monkeypatch.setattr(_notifications_for(state), "_rewrite_all", lambda rows: False)
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post("/api/notifications/ack-all", json={"listed": ["1"]})
            assert resp.status == 500
            assert (await resp.json())["code"] == "persist_failed"
        assert "notification_ack" not in sent
        # Memory is what the file holds, so a retry writes it again.
        assert not next(n for n in state._notification_log if n["ts"] == "1").get("acked")

    @pytest.mark.asyncio
    async def test_a_listed_clear_that_cannot_be_saved_says_so_and_changes_nothing(
        self, home, smart, monkeypatch
    ):
        from kiro_crew.dashboard.state_parts.dashboard_services import _notifications_for

        smart(True)
        state = _state()
        _two_notes(state)
        before = [dict(note) for note in state._notification_log]
        sent: list = []
        monkeypatch.setattr(state, "broadcast_ws", lambda kind, data: sent.append(kind))
        monkeypatch.setattr(_notifications_for(state), "_rewrite_all", lambda rows: False)
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post("/api/notifications/clear", json={"listed": ["1"]})
            assert resp.status == 500
            assert (await resp.json())["code"] == "persist_failed"
        assert state._notification_log == before
        assert "notification_dismiss" not in sent

    @pytest.mark.asyncio
    async def test_a_second_mark_all_read_answers_from_its_own_write(
        self, home, smart, monkeypatch
    ):
        """Two requests read the same note and the first write fails. The second does not
        find the note read in memory: it waits, writes it itself and answers for that."""
        import threading

        from kiro_crew.dashboard.state_parts.dashboard_services import _notifications_for

        smart(True)
        state = _state()
        _two_notes(state)
        sent: list[tuple[str, dict]] = []
        monkeypatch.setattr(state, "broadcast_ws", lambda kind, data: sent.append((kind, data)))
        coordinator = _notifications_for(state)
        first, release = threading.Event(), threading.Event()

        original = coordinator._rewrite_all

        def _slow_then_fail(rows):
            if first.is_set():
                return original(rows)
            first.set()
            assert release.wait(5), "the test never released the first write"
            return False

        monkeypatch.setattr(coordinator, "_rewrite_all", _slow_then_fail)
        async with TestClient(TestServer(_app(state))) as client:
            failing = asyncio.create_task(
                client.post("/api/notifications/ack-all", json={"listed": ["1"]})
            )
            wrote = await asyncio.to_thread(first.wait, 5)  # flake-ok: bounded, loud on a miss
            assert wrote, "Mark all read never wrote"
            second = asyncio.create_task(
                client.post("/api/notifications/ack-all", json={"listed": ["1"]})
            )
            await until_parked(coordinator._rewrite_lock())
            release.set()
            assert (await failing).status == 500
            answer = await second
            assert answer.status == 200
            assert (await answer.json())["unread"] == []
        assert next(n for n in state._notification_log if n["ts"] == "1").get("acked")
        assert sent == [("notification_ack", {"ts": "1"})]

    @pytest.mark.asyncio
    async def test_a_listed_mark_all_read_is_saved_before_memory_changes(
        self, home, smart, monkeypatch
    ):
        """Memory is what the ring evicts by, so it says read only once the file does."""
        from kiro_crew.dashboard.state_parts.dashboard_services import _notifications_for

        smart(True)
        state = _state()
        _two_notes(state)
        coordinator = _notifications_for(state)
        original = coordinator._rewrite_all
        seen: list[bool] = []

        def _look(rows):
            seen.append(
                bool(next(n for n in state._notification_log if n["ts"] == "1").get("acked"))
            )
            return original(rows)

        monkeypatch.setattr(coordinator, "_rewrite_all", _look)
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post("/api/notifications/ack-all", json={"listed": ["1"]})
            assert resp.status == 200
        assert seen == [False]
        assert next(n for n in state._notification_log if n["ts"] == "1").get("acked")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("saved", [True, False])
    async def test_a_mark_unread_sent_while_mark_all_read_is_written_wins(
        self, home, smart, monkeypatch, saved
    ):
        """A Mark unread that lands while Mark all read is being written is the later
        choice, so it is kept, in memory and on disk. One that could not be saved says so,
        and leaves the note read as the first write did."""
        import threading

        from kiro_crew.dashboard.state_parts.dashboard_services import _notifications_for

        smart(True)
        state = _state()
        _two_notes(state)
        coordinator = _notifications_for(state)
        original = coordinator._rewrite_all
        first, release = threading.Event(), threading.Event()

        def _slow(rows):
            if first.is_set():
                return saved and original(rows)
            first.set()
            assert release.wait(5), "the test never released the first write"
            return original(rows)

        monkeypatch.setattr(coordinator, "_rewrite_all", _slow)
        async with TestClient(TestServer(_app(state))) as client:
            bulk = asyncio.create_task(
                client.post("/api/notifications/ack-all", json={"listed": ["1"]})
            )
            wrote = await asyncio.to_thread(first.wait, 5)  # flake-ok: bounded, loud on a miss
            assert wrote, "Mark all read never wrote"
            # A body that names no stored note, of any JSON type, records nothing.
            for other in (["1"], {"ts": "1"}, "gone"):
                resp = await client.post("/api/notifications/unack", json={"ts": other})
                assert (resp.status, await resp.json()) == (200, {"ok": False})
            unread = asyncio.create_task(client.post("/api/notifications/unack", json={"ts": "1"}))
            await until_parked(coordinator._rewrite_lock())
            release.set()
            assert (await bulk).status == 200
            assert (await unread).status == (200 if saved else 500)
        assert next(n for n in state._notification_log if n["ts"] == "1")["acked"] is not saved
        stored = dashboard_state._notifications_path().read_text(encoding="utf-8")
        row = next(json.loads(line) for line in stored.splitlines() if '"ts": "1"' in line)
        assert row["acked"] is not saved

    @pytest.mark.asyncio
    @pytest.mark.parametrize("body", [{"listed": ["1"]}, None], ids=["listed", "whole-feed"])
    async def test_a_mark_all_read_sent_while_a_mark_unread_is_written_wins(
        self, home, smart, monkeypatch, body
    ):
        """The note is still read in memory when Mark all read arrives, and unread by the
        time it can write. It is the later choice, so the note ends read and is named."""
        import threading

        from kiro_crew.dashboard.state_parts.dashboard_services import _notifications_for

        smart(True)
        state = _state()
        _two_notes(state)
        for note in state._notification_log:
            note["acked"] = True
        sent: list[tuple[str, dict]] = []
        monkeypatch.setattr(state, "broadcast_ws", lambda kind, data: sent.append((kind, data)))
        coordinator = _notifications_for(state)
        original = coordinator._rewrite_all
        first, release = threading.Event(), threading.Event()

        def _slow(rows):
            if not first.is_set():
                first.set()
                assert release.wait(5), "the test never released the first write"
            return original(rows)

        monkeypatch.setattr(coordinator, "_rewrite_all", _slow)
        async with TestClient(TestServer(as_owner(_app(state)))) as client:
            unread = asyncio.create_task(client.post("/api/notifications/unack", json={"ts": "1"}))
            wrote = await asyncio.to_thread(first.wait, 5)  # flake-ok: bounded, loud on a miss
            assert wrote, "Mark unread never wrote"
            extra = {} if body is None else {"json": body}
            bulk = asyncio.create_task(client.post("/api/notifications/ack-all", **extra))
            await until_parked(coordinator._rewrite_lock())
            release.set()
            assert (await unread).status == 200
            answer = await bulk
            assert answer.status == 200
            if body is not None:
                assert await answer.json() == {"ok": True, "acked": ["1"], "unread": []}
        assert all(note["acked"] for note in state._notification_log)
        stored = dashboard_state._notifications_path().read_text(encoding="utf-8")
        assert all(json.loads(line)["acked"] for line in stored.splitlines())
        frame = {"ts": "1"} if body is not None else {"ts": "*"}
        assert sent == [("notification_unack", {"ts": "1"}), ("notification_ack", frame)]

    @pytest.mark.asyncio
    async def test_a_note_that_arrives_while_the_whole_feed_is_read_stays_unread_in_every_view(
        self, home, smart, monkeypatch
    ):
        import threading

        from kiro_crew.dashboard.state_parts.dashboard_services import _notifications_for

        smart(True)
        state = _state()
        _two_notes(state)
        before = [note["ts"] for note in state._notification_log]
        sent: list[tuple[str, Any]] = []
        monkeypatch.setattr(state, "broadcast_ws", lambda kind, data: sent.append((kind, data)))
        coordinator = _notifications_for(state)
        original = coordinator._rewrite_all
        first, release = threading.Event(), threading.Event()

        def _slow(rows):
            first.set()
            assert release.wait(5), "the test never released the write"
            return original(rows)

        monkeypatch.setattr(coordinator, "_rewrite_all", _slow)
        async with TestClient(TestServer(as_owner(_app(state)))) as client:
            bulk = asyncio.create_task(client.post("/api/notifications/ack-all"))
            wrote = await asyncio.to_thread(first.wait, 5)  # flake-ok: bounded, loud on a miss
            assert wrote, "Mark all read never wrote"
            state.notify("cron", "Reminder: standup", "now", waits_on_person=True)
            release.set()
            assert (await bulk).status == 200
        assert [note["ts"] for note in state._notification_log if note.get("acked")] == before
        acks = [data["ts"] for kind, data in sent if kind == "notification_ack"]
        assert acks == before

    @pytest.mark.asyncio
    async def test_a_whole_feed_mark_all_read_that_cannot_be_saved_changes_nothing(
        self, home, smart, monkeypatch
    ):
        from kiro_crew.dashboard.state_parts.dashboard_services import _notifications_for

        smart(False)
        state = _state()
        _two_notes(state)
        before = [dict(note) for note in state._notification_log]
        sent: list = []
        monkeypatch.setattr(state, "broadcast_ws", lambda kind, data: sent.append((kind, data)))
        coordinator = _notifications_for(state)
        written = coordinator._rewrite_all
        monkeypatch.setattr(coordinator, "_rewrite_all", lambda rows: False)
        async with TestClient(TestServer(as_owner(_app(state)))) as client:
            resp = await client.post("/api/notifications/ack-all")
            assert (resp.status, (await resp.json())["code"]) == (500, "persist_failed")
            assert state._notification_log == before and sent == []
            monkeypatch.setattr(coordinator, "_rewrite_all", written)
            # A second one finds nothing unread and still tells every view.
            for _ in range(2):
                resp = await client.post("/api/notifications/ack-all")
                assert (resp.status, await resp.json()) == (200, {"ok": True})
        assert all(note["acked"] for note in state._notification_log)
        assert sent == [("notification_ack", {"ts": "*"})] * 2

    @pytest.mark.asyncio
    async def test_a_note_whose_mark_read_was_not_saved_keeps_its_unread_seat(
        self, home, smart, monkeypatch
    ):
        """The ring is full of notes that wait and one arrives while a Mark read is being
        written. The note being marked is still unread in the file, so it is not the one
        the arrival pushes out."""
        import threading

        from kiro_crew.dashboard.state_parts.dashboard_services import _notifications_for

        smart(True)
        state = _state()
        cap = notification_log._MAX_PERSISTED_NOTIFICATIONS
        for i in range(cap):
            state._deliver_note(
                {"ts": f"n{i}", "kind": "cron", "title": "waits", "priority": "critical"}
            )
        coordinator = _notifications_for(state)
        started, release = threading.Event(), threading.Event()

        def _fails(rows):
            started.set()
            assert release.wait(5), "the test never released the write"
            return False

        monkeypatch.setattr(coordinator, "_rewrite_all", _fails)
        marking = asyncio.create_task(state.ack_notification("n150"))
        wrote = await asyncio.to_thread(started.wait, 5)  # flake-ok: bounded, loud on a miss
        assert wrote, "Mark read never wrote"
        state._deliver_note(
            {"ts": "late", "kind": "cron", "title": "waits", "priority": "critical"}
        )
        release.set()
        assert await marking is False
        held = {note["ts"]: bool(note.get("acked")) for note in state._notification_log}
        assert len(held) == cap
        assert held["n150"] is False and held["late"] is False
        assert "n0" not in held, "the oldest unread note is the one that leaves"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("action", ["clear", "ack-all"])
    @pytest.mark.parametrize("listed", ["1", [str(n) for n in range(401)]], ids=["text", "401"])
    async def test_a_list_past_its_bounds_is_refused_and_changes_nothing(
        self, home, smart, action, listed
    ):
        smart(True)
        state = _state()
        _two_notes(state)
        before = [dict(note) for note in state._notification_log]
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post(f"/api/notifications/{action}", json={"listed": listed})
            assert resp.status == 400
        assert state._notification_log == before

    @pytest.mark.asyncio
    @pytest.mark.parametrize("action", ["clear", "ack-all"])
    @pytest.mark.parametrize("raw", [b"not json", b"null", b"[]", b'"x"', b"{}"], ids=repr)
    async def test_a_body_that_is_not_an_object_is_refused_and_changes_nothing(
        self, home, smart, action, raw
    ):
        smart(True)
        state = _state()
        _two_notes(state)
        before = [dict(note) for note in state._notification_log]
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post(
                f"/api/notifications/{action}",
                data=raw,
                headers={"Content-Type": "application/json"},
            )
            assert resp.status == 400
        assert state._notification_log == before

    @pytest.mark.asyncio
    @pytest.mark.parametrize("action", ["clear", "ack-all"])
    @pytest.mark.parametrize(
        "raw", [b"not json", b"[]", b"{}", b'{"listed": null}', b'{"listed": "1"}'], ids=repr
    )
    async def test_with_the_setting_off_a_body_that_names_no_list_is_ignored(
        self, home, smart, action, raw
    ):
        """The whole feed, as before the setting."""
        smart(False)
        state = _state()
        _two_notes(state)
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post(
                f"/api/notifications/{action}",
                data=raw,
                headers={"Content-Type": "application/json"},
            )
            assert resp.status == 200
        assert not [note for note in state._notification_log if not note.get("acked")]

    @pytest.mark.asyncio
    async def test_a_note_held_while_on_is_served_and_counted_as_it_was_once_off(self, home, smart):
        smart(True)
        state = _state()
        _two_notes(state)
        held = state._notification_log[-1]
        assert (held["inbox"], held["priority"]) == ("held", "passive")
        smart(False)
        async with TestClient(TestServer(_app(state))) as client:
            body = await (await client.get("/api/notifications")).json()
        served = {note["ts"]: note["priority"] for note in body["notifications"]}
        assert served["2"] == (held["held_priority"] or "default") != "passive"
        assert body["unread"] == 2
        # The stored note is unchanged, so turning the setting on holds it again.
        assert held["priority"] == "passive"

    @pytest.mark.asyncio
    async def test_with_smart_notification_on_the_unread_count_is_what_waits(self, home, smart):
        smart(False)
        state = _state()
        state._deliver_note({"ts": "1", "kind": "cron", "title": "from before"})
        smart(True)
        state._deliver_note({"ts": "2", "kind": "cron", "title": "waits", "priority": "critical"})
        async with TestClient(TestServer(_app(state))) as client:
            assert (await (await client.get("/api/notifications")).json())["unread"] == 1
            resp = await client.post("/api/notifications/ack-all", json={"listed": ["2"]})
            assert (await resp.json())["acked"] == ["2"]
            # The note from before was not listed: it stays unread, and uncounted.
            assert (await (await client.get("/api/notifications")).json())["unread"] == 0
        assert not state._notification_log[0].get("acked")


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["clear", "ack-all"])
@pytest.mark.parametrize(
    "case", [c for c in _BULK_CASES if c.get("caller") == "teammate"], ids=lambda c: c["name"]
)
async def test_a_teammate_naming_a_note_it_may_not_see_leaves_it_alone(
    tmp_path, monkeypatch, action, case
):
    from test_owner_only_notifications import RELAY_NOTE, TEAMMATE
    from test_owner_only_notifications import _app as _gated_app
    from test_owner_only_notifications import _state as _gated_state
    from test_owner_only_notifications import _team

    state = _gated_state(tmp_path, monkeypatch, "teammate")
    agent = {"source": "system", "channel": "system.agent", "body": "done"}
    state._notification_log = [
        {"ts": "1", "acked": False, "inbox": "waiting", **agent},
        {"ts": "2", "acked": False, "inbox": "held", **agent},
        # Delivered after the press and before the gateway handles the request.
        {"ts": "3", "acked": False, "inbox": "waiting", **agent},
        {"ts": "4", "acked": False, "inbox": "waiting", **RELAY_NOTE},
    ]
    ingress = _team()
    async with TestClient(TestServer(_gated_app(state, ingress))) as client:
        resp = await client.post(
            f"/api/notifications/{action}",
            json={"listed": case["listed"]},
            headers=ingress.stamp_headers([], relay_user=TEAMMATE),
        )
        assert resp.status == 200, await resp.text()
        answer = await resp.json()
    rows = {note["ts"]: note for note in state._notification_log}
    if action == "clear":
        assert (answer["cleared"], sorted(rows)) == (case["cleared"], case["left"])
    else:
        unread = sorted(ts for ts, note in rows.items() if not note["acked"])
        assert (answer["acked"], unread) == (case["acked"], case["unread"])
