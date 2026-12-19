"""The learned Bot note rule step in ``NotificationCoordinator.deliver`` (rfc-bots-learn-when-to-ping).

While ``dashboard.note_feedback`` is off, every producer's note is stored exactly as
main stores it. While it is on, a Bot's note that can teach (not urgent, not an
approval, not ``dnd_exempt``, not a job's or an app's) is stamped ``learn_bot``, and
the Bot's rule for its source shapes it after the channel settings and before Do Not
Disturb and the session mute. No caller can forge the stamps through ``meta``, and
the bridge sends no held note.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from _hot_reload_helpers import write_config as _write
from config_live_helpers import (  # noqa: F401 -- fixtures are used by name
    cfg_file_fixture,
)

from kiro_crew.config import live
from kiro_crew.config.live import ConfigChange
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import member_message_notes, notification_coordinator
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.notification_coordinator import bot_for_note
from kiro_crew.dashboard.state import DashboardState, _ChatSlot
from kiro_crew.dashboard.turn_dispatch import APPROVAL_EXPIRED_NOTE_TITLE
from kiro_crew.notifications.bus import MONITOR_CHANNEL, NotificationPayload

BOT = "builder"
MEMBER = {"slug": BOT, "name": "Builder"}
BOT_THREAD = f"member-{BOT}"
STAMPS = ("learn_bot", "feedback", "learned_rule", "learned_rule_id", "held")


@pytest.fixture(name="home")
def home_fixture(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    for owner in ("dashboard.state", "notifications.settings", "notifications.dnd"):
        monkeypatch.setattr(f"kiro_crew.{owner}.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.notifications.bot_rules.config_dir", lambda: tmp_path)
    return tmp_path


def _switch(monkeypatch: pytest.MonkeyPatch, on: bool) -> None:
    cfg = KiroCrewConfig()
    cfg.dashboard.note_feedback = on
    monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: cfg)


@pytest.fixture(name="learning")
def learning_fixture(home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _switch(monkeypatch, True)
    return home


def _state() -> DashboardState:
    return DashboardState(
        sessions=MagicMock(count=0), crons=MagicMock(), lessons=MagicMock(), start_time=0.0
    )


def _open(state: DashboardState, key: str, *, created_by: str = "", mode: str = "", **flags):
    """Register a live slot and return the session key a caller presents for it."""
    slot = _ChatSlot(key, mode=mode)
    slot._created_by = created_by
    for name, value in flags.items():
        setattr(slot, name, value)
    state._slots[key] = slot
    return effective_session_key(slot)


def _teach(
    state: DashboardState, rule_answer: str, source: str = "system.member"
) -> dict[str, Any]:
    rules = state.notification_bot_rules
    rules.record_answer(BOT, source, "taught-1", rule_answer)
    rules.record_answer(BOT, source, "taught-2", rule_answer)
    return rules.rules()[0]


def _push(state: DashboardState, **fields: Any) -> dict[str, Any]:
    base = dict(source="system", channel="system.agent", title="Build finished", body="42 rows")
    base.update(fields)
    state.notification_bus.push(NotificationPayload(**base))
    return state._notification_log[-1]


# ── the Bot producers ─────────────────────────────────────────────────────────


def _bot_message(state: DashboardState, text: str = "The build is green.") -> dict[str, Any]:
    member_message_notes._publish(state, BOT_THREAD, text, dict(MEMBER), "Builder")
    return state._notification_log[-1]


def _agent_push(state: DashboardState, **over: Any) -> dict[str, Any]:
    fields: dict[str, Any] = dict(
        kind="agent",
        member=dict(MEMBER),
        meta={"slot": BOT_THREAD, "history_key": f"dashboard:{BOT_THREAD}"},
        publisher_session=f"dashboard:{BOT_THREAD}",
    )
    fields.update(over)
    return _push(state, **fields)


def _send_message(state: DashboardState) -> dict[str, Any]:
    state.notify(
        "agent",
        "Builder",
        "Done.",
        meta={"slot": BOT_THREAD},
        member=dict(MEMBER),
        publisher_session=f"dashboard:{BOT_THREAD}",
    )
    return state._notification_log[-1]


def _monitor_notice(state: DashboardState, slot: str = BOT_THREAD) -> dict[str, Any]:
    state.notify(
        "agent", "Monitoring loop finished", "done", meta={"slot": slot}, channel=MONITOR_CHANNEL
    )
    return state._notification_log[-1]


def _worker_push(state: DashboardState) -> dict[str, Any]:
    """A worker chat the Bot's thread opened pushes a note: no member, its own slot."""
    _open(state, BOT_THREAD, mode="member")
    worker = _open(state, "chat-2-200", created_by=BOT_THREAD)
    return _push(state, kind="agent", meta={"slot": "chat-2-200"}, publisher_session=worker)


def _cron_note(state: DashboardState) -> dict[str, Any]:
    return _push(state, channel="system.cron", kind="cron", meta={"slot": BOT_THREAD})


def _approval(state: DashboardState) -> dict[str, Any]:
    return _push(state, channel="system.approval", priority="critical", member=dict(MEMBER))


def _approval_expired(state: DashboardState) -> dict[str, Any]:
    """The gateway's report that a tool approval in the Bot's thread expired (permission_prompt)."""
    state.notify(
        "agent",
        APPROVAL_EXPIRED_NOTE_TITLE,
        "bash in 'Builder' waited 10 minutes for approval and was declined.",
        meta={"slot": BOT_THREAD},
    )
    return state._notification_log[-1]


PRODUCERS = {
    "bot message": _bot_message,
    "agent push": _agent_push,
    "send_message bell": _send_message,
    "monitor notice": _monitor_notice,
    "worker push": _worker_push,
    "job note": _cron_note,
    "approval": _approval,
    "approval expired": _approval_expired,
    "critical": lambda state: _agent_push(state, priority="critical"),
}


def _as_stored(note: dict[str, Any]) -> str:
    """The stored row as bytes, without the fields that differ per delivery."""
    return json.dumps({k: v for k, v in note.items() if k not in ("ts", "tag")}, sort_keys=True)


class TestTheSwitchOff:
    @pytest.mark.parametrize("producer", sorted(PRODUCERS))
    def test_every_producers_note_is_stored_as_main_stores_it(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, producer: str
    ) -> None:
        _switch(monkeypatch, False)
        taught = _state()
        _teach(taught, "not_needed", "system.member")
        _teach(taught, "not_needed", "system.agent")
        _teach(taught, "not_needed", MONITOR_CHANNEL)
        with_rules = PRODUCERS[producer](taught)
        with monkeypatch.context() as main:
            # Main's deliver: the same pipeline with no rule step.
            main.setattr(notification_coordinator, "_learn_from", lambda *args: None)
            plain = PRODUCERS[producer](_state())
        assert _as_stored(with_rules) == _as_stored(plain)
        assert not set(STAMPS) & set(with_rules)

    def test_an_unstarted_watcher_reads_as_off(self, home: Path, monkeypatch) -> None:
        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: None)
        assert "learn_bot" not in _bot_message(_state())


class TestWhichNotesCanTeach:
    @pytest.mark.parametrize(
        "producer",
        ["bot message", "agent push", "send_message bell", "monitor notice", "worker push"],
    )
    def test_a_bots_note_is_stamped_with_its_bot(self, learning: Path, producer: str) -> None:
        note = PRODUCERS[producer](_state())
        assert note["learn_bot"] == BOT

    @pytest.mark.parametrize("producer", ["job note", "approval", "approval expired", "critical"])
    def test_an_urgent_or_job_note_is_never_stamped(self, learning: Path, producer: str) -> None:
        note = PRODUCERS[producer](_state())
        assert "learn_bot" not in note

    def test_a_note_that_asks_the_owner_to_choose_is_never_stamped(self, learning: Path) -> None:
        note = _bot_message(_state(), "Which one? [OPTIONS: ship it | wait]")
        assert "learn_bot" not in note

    def test_an_app_note_is_never_stamped_whatever_its_meta_names(self, learning: Path) -> None:
        state = _state()
        state.notification_bus.register_channel("demo.alerts")
        note = _push(
            state,
            source="app:demo",
            channel="demo.alerts",
            meta={"slot": BOT_THREAD, "session_key": f"dashboard:{BOT_THREAD}"},
        )
        assert "learn_bot" not in note

    def test_a_crew_api_note_is_never_stamped(self, learning: Path) -> None:
        note = _push(
            _state(), source="crew-api:owner", channel="system.crew_api", meta={"slot": BOT_THREAD}
        )
        assert "learn_bot" not in note

    def test_a_note_about_no_bot_is_not_stamped(self, learning: Path) -> None:
        state = _state()
        _open(state, "chat-1-100")
        worker = _open(state, "chat-2-200", created_by="chat-1-100")
        assert "learn_bot" not in _push(state, publisher_session=worker)
        assert "learn_bot" not in _monitor_notice(state, "chat-2-200")

    def test_a_worker_whose_creator_closed_is_not_tied_to_a_bot(self, learning: Path) -> None:
        state = _state()
        worker = _open(state, "chat-2-200", created_by=BOT_THREAD)
        assert "learn_bot" not in _push(state, publisher_session=worker)

    def test_the_walk_stops_at_the_first_bot_thread(self, home: Path) -> None:
        state = _state()
        _open(state, "member-outer", mode="member")
        _open(state, BOT_THREAD, mode="member", created_by="member-outer")
        _open(state, "chat-2-200", created_by=BOT_THREAD)
        note = {"source": "system", "channel": "system.agent", "slot": "chat-2-200"}
        assert bot_for_note(state, note, None) == BOT

    def test_a_created_by_cycle_ends_the_walk(self, home: Path) -> None:
        state = _state()
        _open(state, "chat-1-100", created_by="chat-2-200")
        _open(state, "chat-2-200", created_by="chat-1-100")
        note = {"source": "system", "channel": "system.agent", "slot": "chat-2-200"}
        assert bot_for_note(state, note, None) is None

    def test_a_member_that_is_not_a_slug_is_not_a_bot(self, home: Path) -> None:
        note = {"source": "system", "channel": "system.agent", "member": {"slug": "Not A Slug"}}
        assert bot_for_note(_state(), note, None) is None


class TestTheRules:
    def test_tell_me_now_raises_a_quiet_bot_message_and_says_so(self, learning: Path) -> None:
        state = _state()
        rule = _teach(state, "sooner")
        note = _bot_message(state)
        assert (note["priority"], note["learned_rule"], note["learned_rule_id"]) == (
            "default",
            "now",
            rule["id"],
        )
        assert "silenced" not in note

    def test_tell_me_now_leaves_a_note_that_already_rings_unstamped(self, learning: Path) -> None:
        state = _state()
        _teach(state, "sooner", "system.agent")
        note = _agent_push(state)
        assert note["priority"] == "default"
        assert "learned_rule" not in note

    def test_hold_for_my_digest_stores_a_passive_held_note_the_bridge_does_not_send(
        self, learning: Path
    ) -> None:
        state = _state()
        state.notification_channel_settings.update(
            "system.agent", deliver_to=["slack"], deliver_min_priority="all"
        )
        _teach(state, "later", "system.agent")
        held = _agent_push(state)
        assert (held["priority"], held["held"], held["learned_rule"]) == ("passive", True, "digest")
        assert state.notification_bridge.routes(held) == ()
        # Another Bot's note on the same routed channel is still sent.
        other = _agent_push(state, member={"slug": "other", "name": "Other"}, meta={})
        assert "held" not in other
        assert state.notification_bridge.routes(other) == ("slack",)

    def test_not_needed_never_quiets_the_report_that_a_tool_approval_expired(
        self, learning: Path
    ) -> None:
        state = _state()
        _teach(state, "not_needed", "system.agent")
        assert _agent_push(state)["silenced"] is True
        report = _approval_expired(state)
        assert report["channel"] == "system.agent"
        assert not {"silenced", *STAMPS} & set(report)

    def test_dont_tell_me_silences(self, learning: Path) -> None:
        state = _state()
        _teach(state, "not_needed", MONITOR_CHANNEL)
        note = _monitor_notice(state)
        assert (note["silenced"], note["priority"], note["learned_rule"]) == (
            True,
            "passive",
            "silent",
        )

    def test_a_rule_is_kept_to_its_own_source(self, learning: Path) -> None:
        state = _state()
        _teach(state, "not_needed", MONITOR_CHANNEL)
        note = _bot_message(state)
        assert note["learn_bot"] == BOT
        assert "silenced" not in note and "learned_rule" not in note

    def test_a_channel_mute_stays_a_mute_under_tell_me_now(self, learning: Path) -> None:
        state = _state()
        state.notification_channel_settings.update("system.member", muted=True)
        _teach(state, "sooner")
        note = _bot_message(state)
        assert (note["silenced"], note["priority"], note["learn_bot"]) == (True, "passive", BOT)
        assert "learned_rule" not in note

    def test_do_not_disturb_still_silences_after_tell_me_now(self, learning: Path) -> None:
        state = _state()
        state.notification_dnd.set_manual()
        _teach(state, "sooner")
        note = _bot_message(state)
        assert (note["silenced"], note["priority"]) == (True, "passive")

    def test_the_session_mute_still_silences_after_tell_me_now(self, learning: Path) -> None:
        state = _state()
        _open(state, BOT_THREAD, mode="member", muted=True)
        _teach(state, "sooner")
        note = _bot_message(state)
        assert (note["silenced"], note["priority"]) == (True, "passive")

    def test_a_rule_lowering_a_channel_raised_to_critical_lets_do_not_disturb_hold_it(
        self, learning: Path
    ) -> None:
        state = _state()
        state.notification_channel_settings.update("system.member", priority="critical")
        state.notification_dnd.set_manual()
        _teach(state, "later")
        note = _bot_message(state)
        assert (note["silenced"], note["priority"], note["held"]) == (True, "passive", True)


class TestNoCallerForgesTheStamps:
    FORGED = {
        "learn_bot": BOT,
        "feedback": "later",
        "learned_rule": "silent",
        "learned_rule_id": "a" * 32,
        "held": True,
    }

    @pytest.mark.parametrize("on", [False, True], ids=["off", "on"])
    def test_meta_cannot_set_a_stamp(self, home: Path, monkeypatch, on: bool) -> None:
        _switch(monkeypatch, on)
        note = _push(_state(), meta=dict(self.FORGED))
        assert not set(STAMPS) & set(note)

    def test_an_app_push_cannot_set_a_stamp(self, learning: Path) -> None:
        state = _state()
        state.notification_bus.register_channel("demo.alerts")
        note = _push(state, source="app:demo", channel="demo.alerts", meta=dict(self.FORGED))
        assert not set(STAMPS) & set(note)


class TestTheBridgeHoldsAHeldNote:
    def test_a_held_note_never_routes_even_on_the_all_floor(self, home: Path) -> None:
        state = _state()
        state.notification_channel_settings.update(
            "system.member", deliver_to=["slack"], deliver_min_priority="all"
        )
        note = {"ts": "t1", "channel": "system.member", "priority": "passive", "title": "x"}
        assert state.notification_bridge.routes(note) == ("slack",)
        assert state.notification_bridge.routes({**note, "held": True}) == ()


class TestTheSwitchReachesOpenTabs:
    @pytest.mark.asyncio
    async def test_a_switch_written_outside_the_dashboard_pushes_a_config_refresh(
        self, cfg_file: Path
    ) -> None:
        """`kirocrew config set dashboard.note_feedback true`, an $EDITOR save or another
        dashboard: the bell's buttons and the Settings switch read the key off the shared
        config query, which only a `config` refresh frame invalidates."""
        from aiohttp import web

        from kiro_crew.dashboard.server import _register_config_watch

        state = SimpleNamespace(
            workflow_service=None,
            channel_manager=None,
            push_refresh=MagicMock(),
            set_dynamic_cards_enabled=MagicMock(),
            # The watcher's tear reporter clears the config-syntax bell after a clean parse.
            dismiss_notification=AsyncMock(return_value=(False, True)),
        )
        app = web.Application()
        _register_config_watch(app, state, None)
        subs = {s.name: s for s in app["config_watch_subscriptions"]}
        watcher = live.watch()
        watcher.prime(KiroCrewConfig.load())
        _write(
            cfg_file,
            {
                "agent": {"model": "model-a", "log_level": "INFO"},
                "dashboard": {"note_feedback": True},
            },
        )
        change = await watcher.refresh_now()
        assert change is not None and change.changed == frozenset({"dashboard.note_feedback"})
        assert [c.args for c in state.push_refresh.call_args_list] == [("config",)]
        sub = subs["dashboard.note_feedback"]
        assert sub.prefixes == ("dashboard.note_feedback",)
        cfg = KiroCrewConfig()
        sub.callback()(ConfigChange(old=cfg, new=cfg, changed=frozenset({"overnight_update"})))
        assert state.push_refresh.call_count == 1, "an unrelated key pushes nothing"


class TestTheRuleFileLoadsOffTheLoop:
    @staticmethod
    def _taught_on_disk(home: Path) -> None:
        """A rules file a previous gateway left: Not needed for the Bot's messages."""
        rule = {
            "bot": BOT,
            "source": "system.member",
            "rule": "silent",
            "since": "x",
            "from": ["a", "b"],
            "id": "a" * 32,
        }
        record = {"rules": [rule], "answers": []}
        (home / "notification_bot_rules.json").write_text(json.dumps(record), encoding="utf-8")

    def test_building_the_state_reads_no_rule_file(
        self, learning: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.notifications import bot_rules

        def _no_read(path: Path) -> bytes | None:
            pytest.fail(f"DashboardState read {path} while it was built")

        monkeypatch.setattr(bot_rules, "_read_bytes", _no_read)
        assert _state().notification_bot_rules.rules() == []

    @pytest.mark.asyncio
    async def test_one_read_runs_in_a_worker_while_learning_is_on(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.notifications import bot_rules

        self._taught_on_disk(home)
        reads = 0
        real_read = bot_rules._read

        def _read():
            nonlocal reads
            reads += 1
            return real_read()

        monkeypatch.setattr(bot_rules, "_read", _read)
        state = _state()
        _switch(monkeypatch, False)
        notification_coordinator.load_rules_soon(state)
        await asyncio.gather(*state._background_tasks)
        assert reads == 0
        _switch(monkeypatch, True)
        notification_coordinator.load_rules_soon(state)
        notification_coordinator.load_rules_soon(state)
        await asyncio.gather(*state._background_tasks)
        assert reads == 1
        assert state.notification_bot_rules.rule_for(BOT, "system.member")["rule"] == "silent"

    @pytest.mark.parametrize(
        "entry,bind",
        [
            ("server.start_dashboard", "await site.start()"),
            ("api_entrypoint.start_api_server", "await _start_site(site, port)"),
        ],
    )
    def test_each_gateway_entrypoint_starts_the_read_after_the_socket_binds(
        self, entry: str, bind: str
    ) -> None:
        import inspect

        from kiro_crew.dashboard import server
        from kiro_crew.dashboard.server_runtime import api_entrypoint

        module, name = entry.split(".")
        source = inspect.getsource(
            getattr({"server": server, "api_entrypoint": api_entrypoint}[module], name)
        )
        assert "notification_bot_rules.load" not in source, "nothing awaits it on the boot path"
        primed = source.index("_kick_config_watch(app, state)")
        assert source.index(bind) < primed < source.index("load_rules_soon(state)")
