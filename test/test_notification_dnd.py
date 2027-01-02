"""The gateway's Do Not Disturb, timed or manual, applied at the notification delivery sink.

While it is on, a note that is not urgent is delivered like a muted channel's
(``silenced`` and passive, so no badge, banner, push or bridge delivery); a
critical note, an approval and a note its producer marks ``dnd_exempt`` still
interrupt, though a session mute still holds that last one. A timed one ends on
its own once the clock passes the stored end time; the manual one lasts until it
is set off.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard import state as dashboard_state
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.handlers import messaging
from kiro_crew.dashboard.notification_coordinator import unread_count
from kiro_crew.dashboard.state import DashboardState, _ChatSlot
from kiro_crew.notifications.bus import (
    NotificationPayload,
    NotificationValidationError,
    payload_from_legacy,
)

OWNER = "owner-subject"

NOW = 1_800_000_000.0

# dnd.MAX_DND_SECS as a literal, so parametrize lists need no import at collection;
# test_the_horizon_matches_the_module pins the two together.
HORIZON = 25 * 3600


def _dnd():
    """The module under test, imported on use: prove.py's reverted tree has no
    ``kiro_crew.notifications.dnd``, and a module-level import would stop that
    whole run at collection."""
    from kiro_crew.notifications import dnd

    return dnd


class _Clock:
    def __init__(self, now: float = NOW) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.notifications.settings.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.notifications.dnd.config_dir", lambda: tmp_path)
    return tmp_path


def _state(clock: _Clock) -> DashboardState:
    state = DashboardState(
        sessions=MagicMock(count=0), crons=MagicMock(), lessons=MagicMock(), start_time=0.0
    )
    state.notification_dnd = _dnd().DoNotDisturb(clock)
    return state


def _publish(state: DashboardState, **over) -> dict:
    fields = dict(source="system", channel="system.agent", title="Build finished", body="42 rows")
    fields.update(over)
    state.notification_bus.push(NotificationPayload(**fields))
    return state._notification_log[-1]


class TestSink:
    def test_a_note_is_silenced_while_dnd_runs(self, home):
        clock = _Clock()
        state = _state(clock)
        state.notification_dnd.set(NOW + 3600)
        note = _publish(state)
        assert note["silenced"] is True
        assert note["priority"] == "passive"
        assert unread_count(state._notification_log) == 0

    def test_without_dnd_a_note_interrupts(self, home):
        state = _state(_Clock())
        note = _publish(state)
        assert "silenced" not in note
        assert unread_count(state._notification_log) == 1

    @pytest.mark.parametrize(
        "over",
        [{"priority": "critical"}, {"channel": "system.approval", "priority": "critical"}],
        ids=["critical", "approval"],
    )
    def test_urgent_notes_are_exempt(self, home, over):
        state = _state(_Clock())
        state.notification_dnd.set(NOW + 3600)
        note = _publish(state, **over)
        assert "silenced" not in note
        assert note["priority"] == "critical"
        assert unread_count(state._notification_log) == 1

    @pytest.mark.parametrize("manual", [False, True], ids=["timed", "manual"])
    def test_a_channel_raised_to_critical_is_exempt_but_not_from_a_session_mute(self, home, manual):
        state = _state(_Clock())
        if manual:
            state.notification_dnd.set_manual()
        else:
            state.notification_dnd.set(NOW + 3600)
        state.notification_channel_settings.update("system.agent", priority="critical")
        note = _publish(state)
        assert "silenced" not in note
        assert note["priority"] == "critical"
        muted = _publish(state, publisher_session=_muted_session(state))
        assert muted["silenced"] is True
        assert muted["priority"] == "passive"

    def test_notes_interrupt_again_once_the_end_time_passes(self, home):
        clock = _Clock()
        state = _state(clock)
        state.notification_dnd.set(NOW + 3600)
        assert _publish(state).get("silenced") is True
        clock.now = NOW + 3600
        assert "silenced" not in _publish(state)
        assert state.notification_dnd.until() is None

    def test_manual_dnd_silences_a_plain_note(self, home):
        clock = _Clock()
        state = _state(clock)
        state.notification_dnd.set_manual()
        note = _publish(state)
        assert note["silenced"] is True
        assert note["priority"] == "passive"
        # No end time: a day later it is still on.
        clock.now = NOW + 2 * HORIZON
        assert _publish(state).get("silenced") is True
        assert unread_count(state._notification_log) == 0

    @pytest.mark.parametrize(
        "over",
        [{"priority": "critical"}, {"channel": "system.approval", "priority": "critical"}],
        ids=["critical", "approval"],
    )
    def test_manual_dnd_leaves_urgent_notes_alerting(self, home, over):
        state = _state(_Clock())
        state.notification_dnd.set_manual()
        note = _publish(state, **over)
        assert "silenced" not in note
        assert unread_count(state._notification_log) == 1

    def test_off_ends_manual_dnd(self, home):
        state = _state(_Clock())
        state.notification_dnd.set_manual()
        assert _publish(state).get("silenced") is True
        state.notification_dnd.set(None)
        assert "silenced" not in _publish(state)
        assert state.notification_dnd.view() == {"until": None, "manual": False}

    def test_a_silenced_note_is_not_sent_to_web_push(self, home):
        state = _state(_Clock())
        sent: list[dict] = []
        state._notification_coordinator._web_push_fanout = sent.append
        _publish(state, title="before")
        state.notification_dnd.set(NOW + 3600)
        _publish(state, title="during")
        assert [note["title"] for note in sent] == ["before"]


def _muted_session(state: DashboardState) -> str:
    """Register a live muted slot and return the session key a caller presents for it."""
    slot = _ChatSlot("chat-1-100")
    slot.muted = True
    state._slots[slot.key] = slot
    return effective_session_key(slot)


class TestExemptNotes:
    """A producer marks a note that must interrupt (a chat that asks the user to
    choose, or that failed) ``dnd_exempt``; Do Not Disturb then leaves it alone."""

    def test_an_exempt_note_interrupts_while_dnd_runs(self, home):
        state = _state(_Clock())
        state.notification_dnd.set_manual()
        broadcast: list[dict] = []
        sent: list[dict] = []
        state._broadcast = broadcast.append
        state._notification_coordinator._web_push_fanout = sent.append
        note = _publish(state, dnd_exempt=True)
        assert "silenced" not in note
        assert note["priority"] == "default"
        assert unread_count(state._notification_log) == 1
        assert broadcast == [note]
        assert sent == [note]
        # Delivery-only: read at the sink, never stored, broadcast or pushed.
        assert "dnd_exempt" not in note
        stored = dashboard_state._notifications_path().read_text(encoding="utf-8")
        assert "dnd_exempt" not in stored
        # What stays is the inbox's own mark, for a hub that lists this crew.
        assert note.get("asks_now") is True

    def test_an_urgent_note_is_marked_whatever_priority_its_channel_was_given(self, home):
        """A hub showing this crew reads the mark, as the delivered priority hides the urgency."""
        state = _state(_Clock())
        state.notification_dnd.set_manual()
        state.notification_channel_settings.update("system.agent", priority="default")
        note = _publish(state, priority="critical")
        assert note["priority"] == "default"
        assert "silenced" not in note
        assert note.get("asks_now") is True
        assert "asks_now" not in _publish(state)

    @pytest.mark.parametrize("dnd_on", [False, True], ids=["dnd-off", "dnd-on"])
    def test_an_exempt_note_from_a_muted_session_is_still_silenced(self, home, dnd_on):
        state = _state(_Clock())
        if dnd_on:
            state.notification_dnd.set_manual()
        note = _publish(state, dnd_exempt=True, publisher_session=_muted_session(state))
        assert note["silenced"] is True
        assert note["priority"] == "passive"
        assert unread_count(state._notification_log) == 0

    def test_meta_cannot_forge_the_exemption(self, home):
        state = _state(_Clock())
        state.notification_dnd.set_manual()
        note = _publish(state, meta={"dnd_exempt": True, "asks_now": True})
        assert note["silenced"] is True
        assert "dnd_exempt" not in note
        assert "asks_now" not in note

    @pytest.mark.parametrize("bad", ["yes", 1, None])
    def test_a_non_boolean_exemption_is_refused(self, bad):
        with pytest.raises(NotificationValidationError):
            NotificationPayload(
                source="system", channel="system.agent", title="t", body="", dnd_exempt=bad
            ).validate()

    def test_the_legacy_notify_path_carries_the_exemption(self, home):
        assert payload_from_legacy("agent", "t", "b", dnd_exempt=True).dnd_exempt is True
        state = _state(_Clock())
        state.notification_dnd.set_manual()
        state.notify("agent", "Pick one", "A or B?", dnd_exempt=True)
        assert "silenced" not in state._notification_log[-1]
        state.notify("agent", "Build finished", "42 rows")
        assert state._notification_log[-1]["silenced"] is True
        assert unread_count(state._notification_log) == 1


class TestStoredEndTime:
    def test_the_horizon_matches_the_module(self):
        assert _dnd().MAX_DND_SECS == HORIZON

    def test_survives_a_restart(self, home):
        _dnd().DoNotDisturb(_Clock()).set(NOW + 600)
        assert _dnd().DoNotDisturb(_Clock()).until() == NOW + 600

    def test_manual_survives_a_restart(self, home):
        _dnd().DoNotDisturb(_Clock()).set_manual()
        assert json.loads((home / "notification_dnd.json").read_text()) == {"dnd_manual": True}
        reopened = _dnd().DoNotDisturb(_Clock(NOW + 10 * HORIZON))
        assert reopened.view() == {"until": None, "manual": True}
        assert reopened.suppresses() is True

    def test_a_timed_choice_replaces_manual(self, home):
        dnd = _dnd().DoNotDisturb(_Clock())
        dnd.set_manual()
        assert dnd.set(NOW + 60) == {"until": NOW + 60, "manual": False}
        assert _dnd().DoNotDisturb(_Clock()).view() == {"until": NOW + 60, "manual": False}

    def test_an_expired_end_time_reads_as_off(self, home):
        _dnd().DoNotDisturb(_Clock()).set(NOW + 600)
        assert _dnd().DoNotDisturb(_Clock(NOW + 601)).suppresses() is False

    def test_an_end_time_past_the_horizon_reads_as_off(self, home):
        # The clock was moved back after DND started: the stored end time is now
        # further ahead than any choice offers, so notifications go through.
        _dnd().DoNotDisturb(_Clock()).set(NOW + 3600)
        assert _dnd().DoNotDisturb(_Clock(NOW + 3600 - HORIZON - 1)).suppresses() is False

    @pytest.mark.parametrize(
        "raw",
        [
            '{"dnd_until": "soon"}',
            '{"dnd_until": true}',
            "[1]",
            "not json",
            # An int too large for a float: math.isfinite raises OverflowError on it.
            pytest.param('{"dnd_until": 1' + "0" * 400 + "}", id="int-too-large-for-float"),
            pytest.param('{"dnd_until": "manual"}', id="manual-word-as-until"),
            pytest.param('{"dnd_manual": "true"}', id="manual-not-a-bool"),
            pytest.param('{"dnd_manual": 1}', id="manual-one"),
            pytest.param('{"dnd_manual": false}', id="manual-false"),
            pytest.param('{"dnd_manual": true, "dnd_until": null}', id="manual-beside-until"),
            pytest.param('{"dnd_manual": tru', id="manual-truncated"),
        ],
    )
    def test_a_malformed_file_reads_as_off(self, home, raw):
        (home / "notification_dnd.json").write_text(raw, encoding="utf-8")
        assert _dnd().DoNotDisturb(_Clock()).suppresses() is False

    @pytest.mark.parametrize(
        "until",
        [
            "soon",
            True,
            float("nan"),
            float("inf"),
            NOW,
            NOW - 1,
            NOW + HORIZON + 1,
            pytest.param(10**400, id="int-too-large-for-float"),
        ],
    )
    def test_set_refuses_a_bad_end_time_and_keeps_the_old_one(self, home, until):
        dnd = _dnd().DoNotDisturb(_Clock())
        dnd.set(NOW + 60)
        with pytest.raises(_dnd().DndError):
            dnd.set(until)
        assert dnd.until() == NOW + 60

    def test_set_none_ends_it(self, home):
        dnd = _dnd().DoNotDisturb(_Clock())
        dnd.set(NOW + 60)
        assert dnd.set(None) == {"until": None, "manual": False}
        assert dnd.suppresses() is False
        assert json.loads((home / "notification_dnd.json").read_text()) == {"dnd_until": None}


def _app(state, caller: str | None = None) -> web.Application:
    """The two routes; *caller* stamps the claims token auth gives a dashboard session."""

    @web.middleware
    async def _claims(request: web.Request, handler):
        if caller is not None:
            request["app"] = ""
            request["is_dashboard_user"] = True
            request["user"] = caller
        return await handler(request)

    app = web.Application(middlewares=[_claims])
    app["state"] = state
    app.router.add_get("/api/notifications/dnd", messaging.api_notification_dnd_get)
    app.router.add_put("/api/notifications/dnd", messaging.api_notification_dnd_put)
    return app


@pytest.fixture
def owned(home, monkeypatch):
    """The SEL audit a refusal writes, stubbed; each test's state is owned by :data:`OWNER`."""
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: MagicMock())
    return home


class TestApi:
    @pytest.mark.asyncio
    async def test_get_shape_when_off(self, home):
        state = _state(_Clock())
        async with TestClient(TestServer(_app(state))) as client:
            got = await client.get("/api/notifications/dnd")
            assert got.status == 200
            assert await got.json() == {"until": None, "manual": False}

    @pytest.mark.asyncio
    async def test_put_timed_then_get_and_broadcast(self, home):
        state = _state(_Clock())
        frames: list[tuple] = []
        state.broadcast_ws = lambda kind, data: frames.append((kind, data))
        async with TestClient(TestServer(_app(state))) as client:
            put = await client.put("/api/notifications/dnd", json={"until": NOW + 7200})
            got = await client.get("/api/notifications/dnd")
            assert put.status == 200
            assert await put.json() == {"until": NOW + 7200, "manual": False}
            assert await got.json() == {"until": NOW + 7200, "manual": False}
            cleared = await client.put("/api/notifications/dnd", json={"until": None})
            assert await cleared.json() == {"until": None, "manual": False}
        assert frames == [
            ("notification_dnd", {"until": NOW + 7200, "manual": False}),
            ("notification_dnd", {"until": None, "manual": False}),
        ]

    @pytest.mark.asyncio
    async def test_put_manual_then_get_and_broadcast(self, home):
        state = _state(_Clock())
        frames: list[tuple] = []
        state.broadcast_ws = lambda kind, data: frames.append((kind, data))
        async with TestClient(TestServer(_app(state))) as client:
            put = await client.put("/api/notifications/dnd", json={"manual": True})
            assert put.status == 200
            assert await put.json() == {"until": None, "manual": True}
            got = await client.get("/api/notifications/dnd")
            assert await got.json() == {"until": None, "manual": True}
            off = await client.put("/api/notifications/dnd", json={"until": None})
            assert await off.json() == {"until": None, "manual": False}
        assert frames == [
            ("notification_dnd", {"until": None, "manual": True}),
            ("notification_dnd", {"until": None, "manual": False}),
        ]
        assert json.loads((home / "notification_dnd.json").read_text()) == {"dnd_until": None}

    @pytest.mark.asyncio
    async def test_put_answers_and_broadcasts_the_live_state_not_the_setters(
        self, home, monkeypatch
    ):
        # An overlapping PUT turns it off between this PUT's store and its reply.
        state = _state(_Clock())
        dnd = state.notification_dnd
        real_set_manual = dnd.set_manual

        def _overtaken() -> dict:
            stale = real_set_manual()
            dnd.set(None)
            return stale

        monkeypatch.setattr(dnd, "set_manual", _overtaken)
        frames: list[tuple] = []
        state.broadcast_ws = lambda kind, data: frames.append((kind, data))
        async with TestClient(TestServer(_app(state))) as client:
            put = await client.put("/api/notifications/dnd", json={"manual": True})
            assert await put.json() == {"until": None, "manual": False}
        assert frames == [("notification_dnd", {"until": None, "manual": False})]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "body",
        [
            {"until": NOW - 5},
            {"until": NOW + HORIZON + 60},
            {"until": "x"},
            {"until": True},
            {},
            [1],
            {"manual": False},
            {"manual": "true"},
            {"manual": None},
            {"until": NOW + 60, "manual": True},
            {"until": None, "manual": True},
            {"until": NOW + 60, "extra": 1},
        ],
        ids=[
            "past",
            "beyond-horizon",
            "string",
            "bool",
            "empty",
            "list",
            "manual-false",
            "manual-string",
            "manual-null",
            "both-keys",
            "both-keys-off",
            "extra-key",
        ],
    )
    async def test_put_refuses_a_bad_body(self, home, body):
        state = _state(_Clock())
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.put("/api/notifications/dnd", json=body)
            assert resp.status == 400
            assert (await resp.json())["code"] == "invalid_until"
        assert state.notification_dnd.view() == {"until": None, "manual": False}
        assert not (home / "notification_dnd.json").exists()

    @pytest.mark.asyncio
    async def test_put_refuses_an_int_too_large_for_a_float(self, home):
        state = _state(_Clock())
        body = '{"until": 1' + "0" * 400 + "}"
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.put(
                "/api/notifications/dnd",
                data=body,
                headers={"Content-Type": "application/json"},
            )
            assert resp.status == 400
            assert (await resp.json())["code"] == "invalid_until"
        assert state.notification_dnd.until() is None

    @pytest.mark.asyncio
    async def test_put_refuses_a_session_that_is_not_the_owner_and_writes_nothing(self, owned):
        # A dashboard session holding the owner's empty app claim but another
        # subject: the session a chat link or a non-teammate opens. The channel
        # settings PUT refuses it, and so does this one, before the body is read.
        state = _state(_Clock())
        state.owner_id = OWNER
        frames: list[tuple] = []
        state.broadcast_ws = lambda kind, data: frames.append((kind, data))
        async with TestClient(TestServer(_app(state, caller="session:someone-else"))) as client:
            for body in ({"manual": True}, {"until": NOW + 600}, {"until": None}):
                resp = await client.put("/api/notifications/dnd", json=body)
                assert resp.status == 403
                assert (await resp.json())["code"] == "owner_only"
            got = await client.get("/api/notifications/dnd")
            assert await got.json() == {"until": None, "manual": False}
        assert frames == []
        assert not (owned / "notification_dnd.json").exists()
        assert state.notification_dnd.view() == {"until": None, "manual": False}

    @pytest.mark.asyncio
    async def test_put_admits_the_owner(self, owned):
        state = _state(_Clock())
        state.owner_id = OWNER
        async with TestClient(TestServer(_app(state, caller=OWNER))) as client:
            resp = await client.put("/api/notifications/dnd", json={"manual": True})
            assert resp.status == 200
        assert json.loads((owned / "notification_dnd.json").read_text()) == {"dnd_manual": True}
