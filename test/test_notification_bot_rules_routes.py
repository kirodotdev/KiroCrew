"""The learned Bot note rule routes (``messaging_api/notifications.py``, rfc-bots-learn-when-to-ping).

The owner gate admits the owner or an admitted teammate for answers, Undo and the rule
list. App tokens, internal callers and other dashboard sessions get 403 ``owner_only``;
a relayed pane is also refused for answers and Undo. Each change writes one SEL row
naming the Bot, the source and the answer, and tells the owner's and teammates' tabs
with a frame no app token receives.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import ws_event_scoping_helpers
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from real_dashboard_state import settle_notification_writes
from ws_event_scoping_helpers import _make_state as _ws_state

from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
from kiro_crew.dashboard import member_message_notes
from kiro_crew.dashboard.handlers import messaging
from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.dashboard.state_parts.chat_slot import _ChatSlot
from kiro_crew.dashboard.ws_event_scope import build_allowed_event_set, ws_event_allowed
from kiro_crew.notifications import bot_rules
from kiro_crew.shared_crew import teammate_access

OWNER = "owner-1"
TEAMMATE = "ssm:invite-1"
BOT = "builder"
MEMBER = {"slug": BOT, "name": "Builder"}
_ABSENT = object()
FEEDBACK = "/api/notifications/feedback"
RULES = "/api/notifications/bot-rules"
RULE_ID = "a" * 32

# The WebSocket gate's module caches (its audit dedup included), reset around each test.
_clear_module_caches = ws_event_scoping_helpers._clear_module_caches
_clear_ws_scope_module_caches = ws_event_scoping_helpers._clear_ws_scope_module_caches


@pytest.fixture(autouse=True)
def _settle_writes():
    """Wait for queued notification writes before the home pins are undone."""
    yield
    settle_notification_writes()


@pytest.fixture(name="home")
def home_fixture(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    for owner in ("dashboard.state", "notifications.settings", "notifications.dnd"):
        monkeypatch.setattr(f"kiro_crew.{owner}.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.notifications.bot_rules.config_dir", lambda: tmp_path)
    return tmp_path


@pytest.fixture(name="switch")
def switch_fixture(home: Path, monkeypatch: pytest.MonkeyPatch) -> KiroCrewConfig:
    """``dashboard.note_feedback`` on, in a config that has the Bot ``Builder``."""
    cfg = KiroCrewConfig(agents={"Builder": KiroCrewAgentConfig(display_name="The Builder")})
    cfg.dashboard.note_feedback = True
    monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: cfg)
    return cfg


@pytest.fixture(name="audits")
def audits_fixture(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """The SEL rows the routes write through the facade's ``_sel``."""
    sel = MagicMock()
    shared = MagicMock()
    monkeypatch.setattr(messaging, "_sel", lambda: sel)
    # The shared owner gate audits its own refusals on the SEL singleton.
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: shared)
    sel.shared = shared
    return sel


@pytest.fixture(name="teammate_passes_the_wider_gate")
def teammate_passes_the_wider_gate_fixture(monkeypatch: pytest.MonkeyPatch) -> None:
    # The teammate clears the wider owner gate, as on a shared Crew.
    monkeypatch.setattr(
        teammate_access,
        "teammate_passes_owner_gate",
        lambda request: request.get("user") == TEAMMATE,
    )


def _rows(audits: MagicMock) -> list[tuple[str, str, str]]:
    return [
        (c.kwargs["operation"], c.kwargs["outcome"], c.kwargs["resources"])
        for c in audits.log_api_access.call_args_list
    ]


def _shared_rows(audits: MagicMock) -> list[tuple[str, str, str]]:
    return _rows(audits.shared)


def _state() -> tuple[DashboardState, list[tuple[str, dict]]]:
    state = DashboardState(
        sessions=MagicMock(count=0), crons=MagicMock(), lessons=MagicMock(), start_time=0.0
    )
    state.owner_id = OWNER
    frames: list[tuple[str, dict]] = []
    state.broadcast_ws_owners = lambda kind, data: frames.append((kind, data))
    return state, frames


def _bot_note(state: DashboardState) -> dict[str, Any]:
    member_message_notes._publish(state, f"member-{BOT}", "The build is green.", MEMBER, "Builder")
    return state._notification_log[-1]


def _app(state: DashboardState, *, user: object = OWNER, app_claim: object = "") -> web.Application:
    """The three routes behind a stand-in for the auth middleware's request claims."""

    @web.middleware
    async def claims(request: web.Request, handler):
        if user is not _ABSENT:
            request["user"] = user
        if app_claim is not _ABSENT:
            request["app"] = app_claim
        return await handler(request)

    app = web.Application(middlewares=[claims])
    app["state"] = state
    app.router.add_post(FEEDBACK, messaging.api_notification_feedback)
    app.router.add_get(RULES, messaging.api_notification_bot_rules_get)
    app.router.add_delete(RULES, messaging.api_notification_bot_rules_delete)
    return app


async def _call(
    client: TestClient, method: str, path: str, body: object = _ABSENT, **headers: str
) -> tuple[int, dict]:
    if body is _ABSENT:
        resp = await client.request(method, path, headers=headers)
    else:
        resp = await client.request(method, path, json=body, headers=headers)
    return resp.status, await resp.json()


class _ContendedLock:
    """An ``async with`` lock that records a second caller arriving while it is held."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self.contended = asyncio.Event()

    async def __aenter__(self) -> None:
        if self._lock.locked():
            self.contended.set()
        await self._lock.acquire()

    async def __aexit__(self, *_exc: object) -> None:
        self._lock.release()


def _stored(home: Path, ts: str) -> dict:
    """The note *ts* as ``notifications.jsonl`` holds it."""
    rows = [json.loads(line) for line in (home / "notifications.jsonl").read_text().splitlines()]
    return next(row for row in rows if row.get("ts") == ts)


class TestTheOwnerTeaches:
    @pytest.mark.asyncio
    async def test_an_answer_is_stored_on_the_note_counted_and_audited(
        self, switch, audits, home: Path
    ) -> None:
        state, frames = _state()
        async with TestClient(TestServer(_app(state))) as client:
            note = _bot_note(state)
            status, answer = await _call(
                client, "POST", FEEDBACK, {"ts": note["ts"], "answer": "later"}
            )
        assert (status, answer) == (200, {"ts": note["ts"], "feedback": "later", "rule": None})
        assert note["feedback"] == "later"
        assert _stored(home, note["ts"])["feedback"] == "later"
        assert frames == [("notification_feedback", {"ts": note["ts"], "feedback": "later"})]
        assert _rows(audits) == [
            ("notification_feedback", "ok", "bot=builder source=system.member answer=later")
        ]

    @pytest.mark.asyncio
    async def test_two_later_answers_hold_the_next_note_and_undo_ends_it(
        self, switch, audits, home: Path
    ) -> None:
        state, frames = _state()
        async with TestClient(TestServer(_app(state))) as client:
            first, second = _bot_note(state), _bot_note(state)
            await _call(client, "POST", FEEDBACK, {"ts": first["ts"], "answer": "later"})
            status, answer = await _call(
                client, "POST", FEEDBACK, {"ts": second["ts"], "answer": "later"}
            )
            assert status == 200
            assert answer["rule"] == {
                "bot": BOT,
                "source": "system.member",
                "rule": "digest",
                "since": answer["rule"]["since"],
                "from": [first["ts"], second["ts"]],
                "id": answer["rule"]["id"],
            }
            held = _bot_note(state)
            status, listed = await _call(client, "GET", RULES)
            assert status == 200
            assert listed["rules"] == [{**answer["rule"], "name": "The Builder"}]
            undo = await _call(
                client,
                "DELETE",
                RULES,
                {key: answer["rule"][key] for key in ("bot", "source", "id")},
            )
            after = _bot_note(state)
        # A route that carries even passive notes to a chat app sends the held one nowhere.
        state.notification_channel_settings.update(
            "system.member", deliver_to=["slack"], deliver_min_priority="all"
        )
        assert (held["priority"], held["held"], held["learned_rule"]) == ("passive", True, "digest")
        assert state.notification_bridge.routes(held) == ()
        assert undo == (200, {"removed": True})
        assert after["priority"] == "passive"
        assert "held" not in after and "learned_rule" not in after
        assert state.notification_bridge.routes(after) == ("slack",)
        assert [kind for kind, _ in frames] == [
            "notification_feedback",
            "notification_feedback",
            "notification_bot_rules",
            "notification_bot_rules",
        ]
        assert _rows(audits) == [
            ("notification_feedback", "ok", "bot=builder source=system.member answer=later"),
            (
                "notification_feedback",
                "ok",
                "bot=builder source=system.member answer=later rule=digest",
            ),
            ("notification_bot_rule", "ok", "bot=builder source=system.member"),
        ]

    @pytest.mark.asyncio
    async def test_the_same_answer_again_counts_once_and_writes_no_frame(
        self, switch, audits
    ) -> None:
        state, frames = _state()
        async with TestClient(TestServer(_app(state))) as client:
            note = _bot_note(state)
            for _ in range(2):
                status, answer = await _call(
                    client, "POST", FEEDBACK, {"ts": note["ts"], "answer": "sooner"}
                )
                assert (status, answer["rule"]) == (200, None)
        assert frames == [("notification_feedback", {"ts": note["ts"], "feedback": "sooner"})]

    @pytest.mark.asyncio
    async def test_the_same_answer_on_an_older_note_makes_no_rule(self, switch, audits) -> None:
        state, frames = _state()
        async with TestClient(TestServer(_app(state))) as client:
            notes = [_bot_note(state) for _ in range(3)]
            for note, answer in zip(notes, ("later", "sooner", "later")):
                await _call(client, "POST", FEEDBACK, {"ts": note["ts"], "answer": answer})
            # The first note has left the store's window of the last two answered notes.
            again = await _call(client, "POST", FEEDBACK, {"ts": notes[0]["ts"], "answer": "later"})
            listed = await _call(client, "GET", RULES)
        assert again == (200, {"ts": notes[0]["ts"], "feedback": "later", "rule": None})
        assert listed == (200, {"rules": []})
        assert [kind for kind, _ in frames] == ["notification_feedback"] * 3
        assert len(_rows(audits)) == 4

    @pytest.mark.asyncio
    async def test_a_second_answer_waits_until_the_note_holds_the_first(
        self, switch, audits
    ) -> None:
        state, _frames = _state()
        loop = asyncio.get_running_loop()
        lock = _ContendedLock()
        first_writing, release, later_asked = asyncio.Event(), asyncio.Event(), asyncio.Event()
        write, record = state.set_notification_feedback, state.notification_bot_rules.record_answer

        async def slow_first_write(ts: str, answer: str) -> bool | None:
            if not first_writing.is_set():
                first_writing.set()
                await asyncio.wait_for(release.wait(), 30)
            return await write(ts, answer)

        def spied_record(*args: Any) -> Any:
            if args[3] == "later":  # runs in a worker thread
                loop.call_soon_threadsafe(later_asked.set)
            return record(*args)

        async with TestClient(TestServer(_app(state))) as client:
            note, after = _bot_note(state), _bot_note(state)
            await _call(client, "POST", FEEDBACK, {"ts": note["ts"], "answer": "later"})
            state.set_notification_feedback = slow_first_write
            state.notification_bot_rules.record_answer = spied_record
            state.notification_bot_rules.answering = lock
            sooner = asyncio.create_task(
                _call(client, "POST", FEEDBACK, {"ts": note["ts"], "answer": "sooner"})
            )
            await asyncio.wait_for(first_writing.wait(), 30)
            later = asyncio.create_task(
                _call(client, "POST", FEEDBACK, {"ts": note["ts"], "answer": "later"})
            )
            # Whichever comes first: the second answer waits on the lock, or the store
            # is asked about it while the note still shows Later.
            signals = {
                asyncio.create_task(lock.contended.wait()),
                asyncio.create_task(later_asked.wait()),
            }
            _done, pending = await asyncio.wait(
                signals, timeout=30, return_when=asyncio.FIRST_COMPLETED
            )
            for waiter in pending:
                waiter.cancel()
            release.set()
            assert [r[0] for r in await asyncio.gather(sooner, later)] == [200, 200]
            status, next_answer = await _call(
                client, "POST", FEEDBACK, {"ts": after["ts"], "answer": "sooner"}
            )
        assert note["feedback"] == "later"
        # The window holds the note's Later, so one Sooner on the next note makes no rule.
        assert (status, next_answer["rule"]) == (200, None)

    @pytest.mark.asyncio
    async def test_a_waiting_answer_rechecks_the_switch_under_the_lock(
        self, switch, audits, home: Path
    ) -> None:
        state, frames = _state()
        lock = _ContendedLock()
        first_writing, release = asyncio.Event(), asyncio.Event()
        write = state.set_notification_feedback

        async def hold_first_write(ts: str, answer: str) -> bool | None:
            if not first_writing.is_set():
                first_writing.set()
                await asyncio.wait_for(release.wait(), 30)
            return await write(ts, answer)

        async with TestClient(TestServer(_app(state))) as client:
            holding, waiting = _bot_note(state), _bot_note(state)
            state.set_notification_feedback = hold_first_write
            state.notification_bot_rules.answering = lock
            first = asyncio.create_task(
                _call(client, "POST", FEEDBACK, {"ts": holding["ts"], "answer": "sooner"})
            )
            await asyncio.wait_for(first_writing.wait(), 30)
            second = asyncio.create_task(
                _call(client, "POST", FEEDBACK, {"ts": waiting["ts"], "answer": "later"})
            )
            try:
                await asyncio.wait_for(lock.contended.wait(), 30)
                switch.dashboard.note_feedback = False
            finally:
                release.set()
            first_answer, second_answer = await asyncio.gather(first, second)

        stored = json.loads((home / bot_rules.FILE_NAME).read_text(encoding="utf-8"))
        assert first_answer == (
            200,
            {"ts": holding["ts"], "feedback": "sooner", "rule": None},
        )
        assert second_answer == (
            409,
            {"error": "Learning from answers is off.", "code": "feedback_off"},
        )
        assert [answer["ts"] for answer in stored["answers"]] == [holding["ts"]]
        assert state.notification_bot_rules.rules() == []
        assert "feedback" not in waiting
        assert frames == [("notification_feedback", {"ts": holding["ts"], "feedback": "sooner"})]
        assert _rows(audits) == [
            ("notification_feedback", "ok", "bot=builder source=system.member answer=sooner")
        ]

    @pytest.mark.asyncio
    async def test_a_gone_bot_is_listed_without_a_name(self, switch, audits) -> None:
        state, _frames = _state()
        state.notification_bot_rules.record_answer("gone", "system.member", "t1", "not_needed")
        state.notification_bot_rules.record_answer("gone", "system.member", "t2", "not_needed")
        async with TestClient(TestServer(_app(state))) as client:
            status, listed = await _call(client, "GET", RULES)
        assert status == 200
        assert [(rule["bot"], rule["name"]) for rule in listed["rules"]] == [("gone", None)]

    @pytest.mark.asyncio
    async def test_the_rules_list_reads_a_file_no_read_reached_yet(
        self, switch, home: Path
    ) -> None:
        rule = {
            "bot": BOT,
            "source": "system.member",
            "rule": "digest",
            "since": "x",
            "from": ["a", "b"],
            "id": RULE_ID,
        }
        record = {"rules": [rule], "answers": []}
        (home / "notification_bot_rules.json").write_text(json.dumps(record), encoding="utf-8")
        state, _ = _state()
        async with TestClient(TestServer(_app(state))) as client:
            status, listed = await _call(client, "GET", RULES)
        assert status == 200
        assert [(row["bot"], row["rule"]) for row in listed["rules"]] == [(BOT, "digest")]

    @pytest.mark.asyncio
    async def test_a_stale_undo_leaves_the_newer_rule(self, switch, audits) -> None:
        state, frames = _state()
        async with TestClient(TestServer(_app(state))) as client:
            notes = [_bot_note(state), _bot_note(state)]
            for note in notes:
                await _call(client, "POST", FEEDBACK, {"ts": note["ts"], "answer": "later"})
            old_id = state.notification_bot_rules.rules()[0]["id"]
            for note in notes:
                await _call(client, "POST", FEEDBACK, {"ts": note["ts"], "answer": "not_needed"})
            frames.clear()
            audits.reset_mock()
            undone = await _call(
                client,
                "DELETE",
                RULES,
                {"bot": BOT, "source": "system.member", "id": old_id},
            )
            listed = await _call(client, "GET", RULES)
        assert undone == (200, {"removed": False})
        assert [(rule["rule"], rule["from"]) for rule in listed[1]["rules"]] == [
            ("silent", [note["ts"] for note in notes])
        ]
        assert frames == [] and _rows(audits) == []

    @pytest.mark.asyncio
    async def test_a_stale_undo_leaves_a_re_made_identical_rule(self, switch, audits) -> None:
        state, frames = _state()
        async with TestClient(TestServer(_app(state))) as client:
            notes = [_bot_note(state), _bot_note(state)]
            old_id = ""
            for answer in ("later", "sooner", "later"):
                for note in notes:
                    await _call(client, "POST", FEEDBACK, {"ts": note["ts"], "answer": answer})
                if answer == "later" and not old_id:
                    old_id = state.notification_bot_rules.rules()[0]["id"]
            shown = state.notification_bot_rules.rules()[0]
            frames.clear()
            audits.reset_mock()
            stale = await _call(
                client, "DELETE", RULES, {"bot": BOT, "source": "system.member", "id": old_id}
            )
            listed = await _call(client, "GET", RULES)
            removed = await _call(
                client, "DELETE", RULES, {"bot": BOT, "source": "system.member", "id": shown["id"]}
            )
        assert shown["rule"] == "digest" and shown["id"] != old_id
        assert stale == (200, {"removed": False})
        assert [(row["rule"], row["id"]) for row in listed[1]["rules"]] == [("digest", shown["id"])]
        assert removed == (200, {"removed": True})
        assert frames == [("notification_bot_rules", {})]
        assert _rows(audits) == [
            ("notification_bot_rule", "ok", "bot=builder source=system.member")
        ]

    @pytest.mark.asyncio
    async def test_undo_of_no_rule_removes_nothing_and_says_so(self, switch, audits) -> None:
        state, frames = _state()
        async with TestClient(TestServer(_app(state))) as client:
            got = await _call(
                client,
                "DELETE",
                RULES,
                {"bot": BOT, "source": "system.member", "id": RULE_ID},
            )
        assert got == (200, {"removed": False})
        assert frames == [] and _rows(audits) == []


class TestTheAnswersRefused:
    @pytest.mark.asyncio
    async def test_an_unknown_note_is_404(self, switch, audits) -> None:
        state, _frames = _state()
        async with TestClient(TestServer(_app(state))) as client:
            status, answer = await _call(
                client, "POST", FEEDBACK, {"ts": "nope", "answer": "later"}
            )
        assert (status, answer["code"]) == (404, "not_found")

    @pytest.mark.asyncio
    async def test_a_note_with_no_bot_is_not_learnable(self, switch, audits) -> None:
        state, _frames = _state()
        async with TestClient(TestServer(_app(state))) as client:
            state.notify("cron", "Nightly job", "done", channel="system.cron")
            ts = state._notification_log[-1]["ts"]
            status, answer = await _call(client, "POST", FEEDBACK, {"ts": ts, "answer": "later"})
        assert (status, answer["code"]) == (400, "not_learnable")
        assert state.notification_bot_rules.rules() == []

    @pytest.mark.asyncio
    async def test_a_stored_app_note_with_learn_bot_is_not_learnable(self, switch, audits) -> None:
        state, frames = _state()
        notes = [
            {
                "ts": f"2026-12-18T08:42:0{i}.000-08:00",
                "kind": "app",
                "source": "app:weather",
                "channel": "weather.alerts",
                "priority": "default",
                "title": "T",
                "body": "B",
                "learn_bot": BOT,
            }
            for i in range(2)
        ]
        state._notification_log.extend(notes)
        async with TestClient(TestServer(_app(state))) as client:
            answers = [
                await _call(client, "POST", FEEDBACK, {"ts": note["ts"], "answer": "later"})
                for note in notes
            ]
        assert [(status, answer.get("code")) for status, answer in answers] == [
            (400, "not_learnable"),
            (400, "not_learnable"),
        ]
        assert state.notification_bot_rules.rules() == []
        assert all("feedback" not in note for note in notes)
        assert frames == [] and _rows(audits) == []

    @pytest.mark.asyncio
    async def test_a_private_chat_note_teaches_nothing_but_takes_the_rule(
        self, switch, audits
    ) -> None:
        state, _frames = _state()
        async with TestClient(TestServer(_app(state))) as client:
            for note in (_bot_note(state), _bot_note(state)):
                await _call(client, "POST", FEEDBACK, {"ts": note["ts"], "answer": "later"})
            rules = state.notification_bot_rules.rules()
            # A Temporary chat's note is marked restricted (names_restricted_chat).
            state._slots[f"member-{BOT}"] = _ChatSlot(f"member-{BOT}", memory_mode="temporary")
            private = _bot_note(state)
            status, answer = await _call(
                client, "POST", FEEDBACK, {"ts": private["ts"], "answer": "sooner"}
            )
        assert private["restricted"] is True and "learn_bot" not in private
        assert (private["learned_rule"], private["held"]) == ("digest", True)
        assert (status, answer["code"]) == (400, "not_learnable")
        assert [rule["rule"] for rule in rules] == ["digest"]
        assert state.notification_bot_rules.rules() == rules
        assert "feedback" not in private

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "body",
        [{"ts": "t", "answer": "maybe"}, {"answer": "later"}, {"ts": 3, "answer": "later"}, {}],
    )
    async def test_a_bad_answer_is_400(self, switch, audits, body) -> None:
        state, _frames = _state()
        async with TestClient(TestServer(_app(state))) as client:
            status, answer = await _call(client, "POST", FEEDBACK, body)
        assert (status, answer["code"]) == (400, "invalid_answer")

    @pytest.mark.asyncio
    async def test_a_body_that_is_not_json_is_400(self, switch, audits) -> None:
        state, _frames = _state()
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post(
                FEEDBACK, data="{nope", headers={"Content-Type": "application/json"}
            )
            assert (resp.status, (await resp.json())["code"]) == (400, "invalid_json")
            resp = await client.delete(
                RULES, data="{nope", headers={"Content-Type": "application/json"}
            )
            assert (resp.status, (await resp.json())["code"]) == (400, "invalid_json")

    @pytest.mark.asyncio
    async def test_learning_off_is_409_and_changes_nothing(
        self, switch, audits, monkeypatch
    ) -> None:
        state, frames = _state()
        async with TestClient(TestServer(_app(state))) as client:
            note = _bot_note(state)
            switch.dashboard.note_feedback = False
            status, answer = await _call(
                client, "POST", FEEDBACK, {"ts": note["ts"], "answer": "later"}
            )
        assert (status, answer["code"]) == (409, "feedback_off")
        assert "feedback" not in note and frames == []

    @pytest.mark.asyncio
    async def test_a_rule_store_that_cannot_be_written_is_500_and_the_note_unchanged(
        self, switch, audits, monkeypatch
    ) -> None:
        def _fail(path, data):
            raise OSError("read-only file system")

        monkeypatch.setattr(bot_rules, "rewrite_in_place", _fail)
        state, frames = _state()
        async with TestClient(TestServer(_app(state))) as client:
            note = _bot_note(state)
            status, answer = await _call(
                client, "POST", FEEDBACK, {"ts": note["ts"], "answer": "later"}
            )
            assert (status, answer["code"]) == (500, "persist_failed")
            undo = await _call(
                client,
                "DELETE",
                RULES,
                {"bot": BOT, "source": "system.member", "id": RULE_ID},
            )
        assert "feedback" not in note and frames == [] and _rows(audits) == []
        assert undo == (200, {"removed": False})

    @pytest.mark.asyncio
    async def test_a_note_that_cannot_be_rewritten_is_500_and_unchanged(
        self, switch, audits, home: Path
    ) -> None:
        state, frames = _state()
        async with TestClient(TestServer(_app(state))) as client:
            note = _bot_note(state)
            state._notification_coordinator._rewrite_all = lambda rows: False
            status, answer = await _call(
                client, "POST", FEEDBACK, {"ts": note["ts"], "answer": "later"}
            )
        assert (status, answer["code"]) == (500, "persist_failed")
        assert "feedback" not in note and frames == []
        assert _rows(audits) == [
            (
                "notification_feedback",
                "error",
                "bot=builder source=system.member answer=later note=unsaved",
            )
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("fail", "expect", "detail"),
        [
            ("unsaved", (500, "persist_failed"), "note=unsaved"),
            ("gone", (404, "not_found"), "note=gone"),
        ],
    )
    async def test_a_rule_the_store_made_is_audited_and_announced_when_the_note_write_fails(
        self, switch, audits, fail: str, expect: tuple[int, str], detail: str
    ) -> None:
        state, frames = _state()
        async with TestClient(TestServer(_app(state))) as client:
            first, second = _bot_note(state), _bot_note(state)
            await _call(client, "POST", FEEDBACK, {"ts": first["ts"], "answer": "later"})
            if fail == "unsaved":
                state._notification_coordinator._rewrite_all = lambda rows: False
            else:

                async def _gone(ts: str, feedback: str) -> None:
                    return None

                state.set_notification_feedback = _gone
            status, answer = await _call(
                client, "POST", FEEDBACK, {"ts": second["ts"], "answer": "later"}
            )
            listed = await _call(client, "GET", RULES)
        assert (status, answer["code"]) == expect
        assert [(r["bot"], r["rule"]) for r in listed[1]["rules"]] == [(BOT, "digest")]
        assert frames[-1] == ("notification_bot_rules", {})
        assert _rows(audits)[-1] == (
            "notification_feedback",
            "error",
            f"bot=builder source=system.member answer=later rule=digest {detail}",
        )

    @pytest.mark.asyncio
    async def test_an_answer_after_a_failed_note_write_counts_against_the_rule_store(
        self, switch, audits
    ) -> None:
        state, _frames = _state()
        async with TestClient(TestServer(_app(state))) as client:
            first, second = _bot_note(state), _bot_note(state)
            await _call(client, "POST", FEEDBACK, {"ts": first["ts"], "answer": "sooner"})
            rewrite = state._notification_coordinator._rewrite_all
            state._notification_coordinator._rewrite_all = lambda rows: False
            failed = await _call(client, "POST", FEEDBACK, {"ts": first["ts"], "answer": "later"})
            state._notification_coordinator._rewrite_all = rewrite
            await _call(client, "POST", FEEDBACK, {"ts": first["ts"], "answer": "sooner"})
            fourth = await _call(client, "POST", FEEDBACK, {"ts": second["ts"], "answer": "later"})
            listed = await _call(client, "GET", RULES)
        assert (failed[0], failed[1]["code"]) == (500, "persist_failed")
        assert fourth == (
            200,
            {"ts": second["ts"], "feedback": "later", "rule": None},
        )
        assert listed == (200, {"rules": []})

    @pytest.mark.asyncio
    async def test_a_rule_file_that_cannot_be_read_is_409_and_left_as_it_is(
        self, switch, audits, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        record = home / bot_rules.FILE_NAME
        record.write_text('{"rules": [], "answers": []}\n', encoding="utf-8")
        before = record.read_bytes()

        def _unreadable(path: Path) -> bytes | None:
            raise OSError(5, "Input/output error")

        monkeypatch.setattr(bot_rules, "_read_bytes", _unreadable)
        state, frames = _state()
        async with TestClient(TestServer(_app(state))) as client:
            note = _bot_note(state)
            listed = await _call(client, "GET", RULES)
            answered = await _call(client, "POST", FEEDBACK, {"ts": note["ts"], "answer": "later"})
            undone = await _call(
                client,
                "DELETE",
                RULES,
                {"bot": BOT, "source": "system.member", "id": RULE_ID},
            )
        assert (listed[0], listed[1].get("code")) == (409, "store_unreadable")
        assert (answered[0], answered[1]["code"]) == (409, "store_unreadable")
        assert (undone[0], undone[1]["code"]) == (409, "store_unreadable")
        assert "feedback" not in note and frames == [] and _rows(audits) == []
        assert record.read_bytes() == before

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "body",
        [
            {"bot": "Not A Slug", "source": "x", "id": RULE_ID},
            {"bot": BOT, "id": RULE_ID},
            {},
            {"bot": BOT, "source": "system.member"},
            {"bot": BOT, "source": "system.member", "id": "not-hex"},
            {"bot": BOT, "source": "system.member", "id": "a" * 31},
            {"bot": BOT, "source": "system.member", "id": "A" * 32},
        ],
    )
    async def test_a_bad_rule_to_remove_is_400(self, switch, audits, body) -> None:
        state, _frames = _state()
        async with TestClient(TestServer(_app(state))) as client:
            status, answer = await _call(client, "DELETE", RULES, body)
        assert (status, answer["code"]) == (400, "invalid_rule")


class TestWhoMayTeach:
    REFUSED_CALLERS = {
        "an app token": {"user": "app:notes", "app_claim": "notes"},
        "an internal-secret caller": {"user": _ABSENT, "app_claim": _ABSENT},
        "a non-owner dashboard subject": {"user": "slack:U123", "app_claim": ""},
    }

    async def _try_to_teach(self, client: TestClient, ts: str, **headers: str) -> None:
        status, answer = await _call(
            client, "POST", FEEDBACK, {"ts": ts, "answer": "later"}, **headers
        )
        assert (status, answer["code"]) == (403, "owner_only")
        status, answer = await _call(
            client,
            "DELETE",
            RULES,
            {"bot": BOT, "source": "system.member", "id": RULE_ID},
            **headers,
        )
        assert (status, answer["code"]) == (403, "owner_only")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("caller", sorted(REFUSED_CALLERS))
    @pytest.mark.usefixtures("teammate_passes_the_wider_gate")
    async def test_other_callers_are_refused_and_change_nothing(
        self, switch, audits, caller: str
    ) -> None:
        state, frames = _state()
        state.notification_bot_rules.record_answer(BOT, "system.member", "t1", "later")
        state.notification_bot_rules.record_answer(BOT, "system.member", "t2", "later")
        async with TestClient(TestServer(_app(state, **self.REFUSED_CALLERS[caller]))) as client:
            note = _bot_note(state)
            await self._try_to_teach(client, note["ts"])
        assert "feedback" not in note and frames == []
        assert state.notification_bot_rules.rule_for(BOT, "system.member")["rule"] == "digest"
        assert _rows(audits) == []
        assert _shared_rows(audits) == [
            ("notification_feedback", "denied", "non_owner_block"),
            ("notification_bot_rule", "denied", "non_owner_block"),
        ]

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("teammate_passes_the_wider_gate")
    async def test_an_admitted_teammate_answers_and_undoes(
        self, switch, audits, home: Path
    ) -> None:
        state, frames = _state()
        async with TestClient(TestServer(_app(state, user=TEAMMATE))) as client:
            first, second = _bot_note(state), _bot_note(state)
            first_answer = await _call(
                client, "POST", FEEDBACK, {"ts": first["ts"], "answer": "later"}
            )
            second_answer = await _call(
                client, "POST", FEEDBACK, {"ts": second["ts"], "answer": "later"}
            )
            rule = second_answer[1]["rule"]
            undone = await _call(
                client,
                "DELETE",
                RULES,
                {key: rule[key] for key in ("bot", "source", "id")},
            )
        assert first_answer == (
            200,
            {"ts": first["ts"], "feedback": "later", "rule": None},
        )
        assert second_answer[0] == 200 and rule["rule"] == "digest"
        assert undone == (200, {"removed": True})
        assert first["feedback"] == second["feedback"] == "later"
        assert _stored(home, first["ts"])["feedback"] == "later"
        assert _stored(home, second["ts"])["feedback"] == "later"
        assert state.notification_bot_rules.rules() == []
        assert [kind for kind, _ in frames] == [
            "notification_feedback",
            "notification_feedback",
            "notification_bot_rules",
            "notification_bot_rules",
        ]
        assert _rows(audits) == [
            ("notification_feedback", "ok", "bot=builder source=system.member answer=later"),
            (
                "notification_feedback",
                "ok",
                "bot=builder source=system.member answer=later rule=digest",
            ),
            ("notification_bot_rule", "ok", "bot=builder source=system.member"),
        ]
        assert _shared_rows(audits) == []

    @pytest.mark.asyncio
    async def test_a_request_the_pane_relay_forwarded_is_refused(self, switch, audits) -> None:
        state, frames = _state()
        async with TestClient(TestServer(_app(state))) as client:
            note = _bot_note(state)
            await self._try_to_teach(client, note["ts"], **{PANE_RELAY_MARKER: "1"})
        assert "feedback" not in note and frames == []
        assert [resources for _op, _outcome, resources in _rows(audits)] == ["relayed_pane"] * 2
        assert _shared_rows(audits) == []

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("teammate_passes_the_wider_gate")
    async def test_a_teammate_reads_the_rules(self, switch, audits) -> None:
        state, _frames = _state()
        state.notification_bot_rules.record_answer(BOT, "system.member", "t1", "sooner")
        state.notification_bot_rules.record_answer(BOT, "system.member", "t2", "sooner")
        async with TestClient(TestServer(_app(state, user=TEAMMATE))) as client:
            status, listed = await _call(client, "GET", RULES)
        assert status == 200
        assert [(r["bot"], r["rule"], r["name"]) for r in listed["rules"]] == [
            (BOT, "now", "The Builder")
        ]
        assert _shared_rows(audits) == []

    @pytest.mark.asyncio
    async def test_an_app_token_cannot_read_the_rules(self, switch, audits) -> None:
        state, _frames = _state()
        async with TestClient(
            TestServer(_app(state, user="app:notes", app_claim="notes"))
        ) as client:
            status, answer = await _call(client, "GET", RULES)
        assert (status, answer["code"]) == (403, "owner_only")
        assert _rows(audits) == []
        assert _shared_rows(audits) == [("notifications.bot_rules", "denied", "non_owner_block")]

    @pytest.mark.asyncio
    async def test_another_dashboard_session_cannot_read_the_rules(self, switch, audits) -> None:
        state, _frames = _state()
        async with TestClient(TestServer(_app(state, user="slack:U123"))) as client:
            status, answer = await _call(client, "GET", RULES)
        assert (status, answer["code"]) == (403, "owner_only")
        assert _rows(audits) == []
        assert _shared_rows(audits) == [("notifications.bot_rules", "denied", "non_owner_block")]


class TestTheFramesReachNoAppToken:
    @pytest.mark.parametrize(
        ("event", "frame"),
        [
            ("notification_feedback", {"ts": "t1", "feedback": "later"}),
            ("notification_bot_rules", {}),
        ],
    )
    def test_a_wildcard_manifest_is_denied_as_owner_only(
        self, monkeypatch: pytest.MonkeyPatch, event: str, frame: dict
    ) -> None:
        sel = MagicMock()
        monkeypatch.setattr("kiro_crew.sel.sel", lambda: sel)
        allowed = build_allowed_event_set(["*"])
        assert (
            ws_event_allowed(event, frame, app="notes", allowed_events=allowed, state=_ws_state())
            is False
        )
        outcomes = [c.kwargs.get("outcome") for c in sel.log_api_access.call_args_list]
        assert outcomes == ["denied:owner_only"]
