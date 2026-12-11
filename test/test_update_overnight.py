"""The overnight update: when it fires, which zone it follows, and what guards its restart.

Covers :mod:`kiro_crew.update_overnight` and the ``overnight_update`` config key
that replaced ``auto_update`` (an old false does not carry over; a new false does).
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest
from config_loader_helpers import _load_from_dict

from kiro_crew import update_overnight

UTC = timezone.utc
TOKYO = ZoneInfo("Asia/Tokyo")


def _ts(*args: int, tz=UTC) -> float:
    return datetime(*args, tzinfo=tz).timestamp()


# ── next_midnight ───────────────────────────────────────────────────────────


class TestNextMidnight:
    def test_plain_day(self):
        assert update_overnight.next_midnight(_ts(2026, 12, 8, 20, 0, tz=TOKYO), TOKYO) == _ts(
            2026, 12, 9, 0, 0, tz=TOKYO
        )

    def test_exactly_midnight_is_the_next_one(self):
        now = _ts(2026, 12, 9, 0, 0, tz=TOKYO)
        assert update_overnight.next_midnight(now, TOKYO) == _ts(2026, 12, 10, 0, 0, tz=TOKYO)

    def test_fall_back_day_uses_the_new_offset(self):
        zone = ZoneInfo("America/Los_Angeles")
        # The fall-back day (02:00 PDT -> 01:00 PST): the next midnight is 00:00 PST, 08:00 UTC.
        now = _ts(2026, 11, 1, 12, 0, tz=zone)
        assert update_overnight.next_midnight(now, zone) == _ts(2026, 11, 2, 8, 0)

    def test_spring_forward_day_uses_the_new_offset(self):
        zone = ZoneInfo("America/Los_Angeles")
        now = _ts(2026, 3, 8, 12, 0, tz=zone)  # springs forward at 02:00 that day
        assert update_overnight.next_midnight(now, zone) == _ts(2026, 3, 9, 7, 0)

    def test_a_midnight_the_clock_skips_lands_just_after_the_gap(self):
        # Chile springs forward at 24:00, so that day's 00:00 never happens locally.
        zone = ZoneInfo("America/Santiago")
        now = _ts(2026, 9, 5, 12, 0, tz=zone)
        got = update_overnight.next_midnight(now, zone)
        local = datetime.fromtimestamp(got, tz=zone)
        assert (local.date().isoformat(), local.hour) == ("2026-09-06", 1)

    def test_a_repeated_midnight_takes_its_first_pass(self):
        # Cuba falls back at 01:00 -> 00:00, so that night's 00:30 happens twice.
        zone = ZoneInfo("America/Havana")
        now = _ts(2026, 10, 31, 12, 0, tz=zone)
        assert update_overnight.next_midnight(now, zone) == _ts(2026, 11, 1, 4, 0)


# ── overnight_zone ───────────────────────────────────────────────────────────


class TestOvernightZone:
    def _zone(self, config: str, host: str):
        with (
            patch("kiro_crew.cron.published_config_timezone", return_value=config),
            patch("kiro_crew.host_timezone.published_host_timezone", return_value=host),
        ):
            return update_overnight.overnight_zone()

    def test_configured_zone_wins(self):
        name, zone = self._zone("Europe/Berlin", "Asia/Tokyo")
        assert name == "Europe/Berlin" and zone == ZoneInfo("Europe/Berlin")

    def test_unset_zone_falls_back_to_the_host(self):
        assert self._zone("", "Asia/Tokyo")[0] == "Asia/Tokyo"

    def test_local_zone_falls_back_to_the_host(self):
        assert self._zone("local", "Asia/Tokyo")[0] == "Asia/Tokyo"

    def test_a_zone_that_does_not_load_falls_back_to_the_host(self):
        assert self._zone("Not/AZone", "Asia/Tokyo")[0] == "Asia/Tokyo"

    def test_no_zone_anywhere_uses_the_process_offset(self):
        name, zone = self._zone("", "")
        assert name == "local" and zone is not None


# ── jitter ───────────────────────────────────────────────────────────────────


class TestJitter:
    def test_seeded_from_the_install_id_and_bounded(self, monkeypatch):
        seeds: list[str] = []

        class _Rng:
            def __init__(self, seed: str) -> None:
                seeds.append(seed)

            def random(self) -> float:
                return 0.999999

        monkeypatch.setattr("kiro_crew.beacon.install_id", lambda create=True: "install-a")
        monkeypatch.setattr(update_overnight, "_seeded_random", _Rng)
        got = update_overnight.jitter_secs()
        assert seeds == ["install-a"]
        assert 0 <= got < update_overnight.JITTER_MAX_SECS

    def test_two_hosts_get_different_delays(self):
        a = update_overnight._seeded_random("host-a").random()
        b = update_overnight._seeded_random("host-b").random()
        assert a != b


# ── sleep_until_next ─────────────────────────────────────────────────────────


class _Clock:
    """A frozen wall clock that ``_sleep`` advances."""

    def __init__(self, start: float) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def wall(self) -> float:
        return self.now

    async def sleep(self, secs: float) -> None:
        self.sleeps.append(secs)
        self.now += secs


@pytest.fixture
def zone_name():
    return {"zone": ("Asia/Tokyo", TOKYO)}


@pytest.fixture
def tokyo_clock(monkeypatch, zone_name):
    clock = _Clock(_ts(2026, 12, 8, 23, 0, tz=TOKYO))
    monkeypatch.setattr(update_overnight, "_wall", clock.wall)
    monkeypatch.setattr(update_overnight, "_sleep", clock.sleep)
    monkeypatch.setattr(update_overnight, "overnight_zone", lambda: zone_name["zone"])
    monkeypatch.setattr(update_overnight, "jitter_secs", lambda: 300.0)  # flake-ok: fixed, no wait
    return clock


class TestSleepUntilNext:
    def test_the_night_before_the_interval_wakes_it(self, tokyo_clock):
        end = asyncio.run(update_overnight.sleep_until_next(12 * 3600))
        assert tokyo_clock.now == _ts(2026, 12, 9, 0, 5, tz=TOKYO)  # midnight + jitter
        assert end == _ts(2026, 12, 9, 6, 0, tz=TOKYO)
        assert max(tokyo_clock.sleeps) <= update_overnight._MAX_SLEEP_SECS

    def test_the_interval_before_midnight_is_not_a_night(self, tokyo_clock):
        assert asyncio.run(update_overnight.sleep_until_next(600)) is None
        assert tokyo_clock.now == _ts(2026, 12, 8, 23, 10, tz=TOKYO)

    def test_a_wake_inside_the_window_after_a_suspend_still_runs(self, tokyo_clock):
        anchor = tokyo_clock.now
        tokyo_clock.now = _ts(2026, 12, 9, 3, 0, tz=TOKYO)  # the host slept until 03:00
        end = asyncio.run(update_overnight.sleep_until_next(600, anchor))
        assert end == _ts(2026, 12, 9, 6, 0, tz=TOKYO)

    def test_a_wake_between_midnight_and_the_trigger_keeps_tonight(self, tokyo_clock):
        # A 12 h check phase that lands at 00:01, before this host's 00:05 trigger.
        tokyo_clock.now = _ts(2026, 12, 9, 0, 1, tz=TOKYO)
        end = asyncio.run(update_overnight.sleep_until_next(12 * 3600, tokyo_clock.now))
        assert tokyo_clock.now == _ts(2026, 12, 9, 0, 5, tz=TOKYO)
        assert end == _ts(2026, 12, 9, 6, 0, tz=TOKYO)

    def test_a_call_inside_a_night_not_yet_run_returns_it_at_once(self, tokyo_clock):
        # A check that ran past the 00:05 trigger: the next sleep still gets its night.
        tokyo_clock.now = _ts(2026, 12, 9, 0, 20, tz=TOKYO)
        end = asyncio.run(update_overnight.sleep_until_next(300))
        assert end == _ts(2026, 12, 9, 6, 0, tz=TOKYO)
        assert tokyo_clock.sleeps == []

    def test_tonight_is_found_from_the_local_date_after_a_23_hour_day(self):
        # The day after Los Angeles springs forward is preceded by a 23-hour day,
        # so 24 h back from 00:20 lands on the night before; the local date does not.
        zone = ZoneInfo("America/Los_Angeles")
        now = _ts(2026, 3, 9, 0, 20, tz=zone)
        trigger, end = update_overnight.current_trigger(now, zone, 300.0)
        assert trigger == _ts(2026, 3, 9, 0, 5, tz=zone)
        assert end == _ts(2026, 3, 9, 6, 0, tz=zone)

    def test_a_night_already_run_is_not_run_again(self, tokyo_clock):
        tokyo_clock.now = _ts(2026, 12, 9, 0, 20, tz=TOKYO)
        done = _ts(2026, 12, 9, 6, 0, tz=TOKYO)
        assert asyncio.run(update_overnight.sleep_until_next(300, handled=done)) is None
        assert tokyo_clock.now == _ts(2026, 12, 9, 0, 25, tz=TOKYO)

    def test_a_window_the_host_slept_through_is_skipped(self, tokyo_clock):
        anchor = tokyo_clock.now
        tokyo_clock.now = _ts(2026, 12, 9, 7, 0, tz=TOKYO)
        assert asyncio.run(update_overnight.sleep_until_next(600, anchor)) is None

    def test_a_zone_change_while_waiting_moves_the_target(self, tokyo_clock, zone_name):
        berlin = ZoneInfo("Europe/Berlin")
        calls = {"n": 0}
        real_sleep = tokyo_clock.sleep

        async def sleep(secs: float) -> None:
            calls["n"] += 1
            if calls["n"] == 1:
                zone_name["zone"] = ("Europe/Berlin", berlin)
            await real_sleep(secs)

        tokyo_clock.sleep = sleep  # type: ignore[method-assign]
        with patch.object(update_overnight, "_sleep", sleep):
            end = asyncio.run(update_overnight.sleep_until_next(48 * 3600))
        assert tokyo_clock.now == _ts(2026, 12, 9, 0, 5, tz=berlin)
        assert end == _ts(2026, 12, 9, 6, 0, tz=berlin)


# ── waiting_version: the route table ────────────────────────────────────────


class TestWaitingVersion:
    @pytest.fixture
    def routes(self, monkeypatch):
        from kiro_crew import update_restart_ready

        knobs = SimpleNamespace(edition="", reaches=True, live_target=None)
        monkeypatch.setattr(
            update_overnight,
            "_lifecycle_answer",
            lambda m: knobs.edition if m == "overnight_target" else "",
        )
        monkeypatch.setattr(
            "kiro_crew.platform.wheel_apply.restart_reaches", lambda v: knobs.reaches
        )
        monkeypatch.setattr("kiro_crew.service.live_target.read_target", lambda: knobs.live_target)
        from kiro_crew.dashboard.handlers import updates_verdict

        # The last check offers 9.9.9 on the followed channel.
        for key, value in {
            "check_status": "succeeded",
            "update_available": True,
            "channel_move_pending": False,
            "latest_version": "9.9.9",
        }.items():
            monkeypatch.setitem(updates_verdict._update_info, key, value)
        from kiro_crew.platform import update_capability

        knobs.effect = SimpleNamespace(
            effect=update_capability.AUTO_EFFECT_INSTALL, route=update_capability.AUTO_ROUTE_WHEEL
        )
        monkeypatch.setattr(update_capability, "auto_update_effect", lambda: knobs.effect)
        update_restart_ready.clear()
        yield knobs
        update_restart_ready.clear()

    @pytest.mark.parametrize(("unattended", "waits"), [(True, "9.9.9"), (False, "")])
    def test_a_build_below_the_policy_floor_restarts_when_the_policy_allows_it(
        self, routes, monkeypatch, unattended, waits
    ):
        from kiro_crew import update_restart_ready
        from kiro_crew.platform import update_capability

        update_restart_ready.mark(update_restart_ready.REASON_STAGED, version="9.9.9")
        routes.effect = SimpleNamespace(
            effect=update_capability.AUTO_EFFECT_MANDATORY, route=update_capability.AUTO_ROUTE_WHEEL
        )
        monkeypatch.setattr(
            "kiro_crew.platform.update_governance.unattended_apply_allowed", lambda: unattended
        )
        assert update_overnight.waiting_version("1.0.0") == waits

    def test_a_policy_that_turned_unattended_applies_off_stops_the_restart(self, routes):
        # `updates.unattended_apply: false` after the build was staged: notify only.
        from kiro_crew import update_restart_ready

        update_restart_ready.mark(update_restart_ready.REASON_STAGED, version="9.9.9")
        routes.effect = SimpleNamespace(effect="notify", route="wheel")
        assert update_overnight.waiting_version("1.0.0") == ""

    def test_staged_managed_venv_build_waits(self, routes):
        from kiro_crew import update_restart_ready

        update_restart_ready.mark(update_restart_ready.REASON_STAGED, version="9.9.9")
        assert update_overnight.waiting_version("1.0.0") == "9.9.9"

    @pytest.mark.parametrize(
        "verdict",
        [
            # The owner moved to a channel whose latest release is older.
            {"update_available": False, "latest_version": "0.9.0"},
            {"channel_move_pending": True},
            # A newer release superseded the staged build.
            {"latest_version": "9.9.10"},
            {"check_status": "failed"},
        ],
    )
    def test_a_staged_build_the_last_check_does_not_offer_waits_for_nothing(
        self, routes, monkeypatch, verdict
    ):
        from kiro_crew import update_restart_ready
        from kiro_crew.dashboard.handlers import updates_verdict

        update_restart_ready.mark(update_restart_ready.REASON_STAGED, version="9.9.9")
        for key, value in verdict.items():
            monkeypatch.setitem(updates_verdict._update_info, key, value)
        assert update_overnight.waiting_version("1.0.0") == ""

    def test_nothing_staged_waits_for_nothing(self, routes):
        assert update_overnight.waiting_version("1.0.0") == ""

    def test_a_restart_that_would_not_reach_the_build_waits_for_nothing(self, routes):
        from kiro_crew import update_restart_ready

        update_restart_ready.mark(update_restart_ready.REASON_STAGED, version="9.9.9")
        routes.reaches = False
        assert update_overnight.waiting_version("1.0.0") == ""

    def test_the_running_version_is_never_waiting(self, routes):
        from kiro_crew import update_restart_ready

        update_restart_ready.mark(update_restart_ready.REASON_STAGED, version="1.0.0")
        routes.edition = "1.0.0"
        assert update_overnight.waiting_version("1.0.0") == ""

    def test_assets_gone_is_not_an_update(self, routes):
        from kiro_crew import update_restart_ready

        update_restart_ready.mark(update_restart_ready.REASON_ASSETS_GONE)
        assert update_overnight.waiting_version("1.0.0") == ""

    def test_the_edition_names_its_own_target(self, routes):
        routes.edition = "9.9.9"
        assert update_overnight.waiting_version("1.0.0") == "9.9.9"

    def test_an_armed_update_alone_is_never_restarted_for(self, routes, tmp_path, monkeypatch):
        # A git checkout or a policy install the person armed: the overnight cycle
        # neither arms nor restarts for it.
        from kiro_crew import update_next_start

        monkeypatch.setattr(
            update_next_start, "read", lambda: SimpleNamespace(armed_version="9.9.9")
        )
        assert update_overnight.waiting_version("1.0.0") == ""

    def test_the_default_lifecycle_answers_nothing(self):
        from kiro_crew.platform.defaults import DefaultGatewayLifecycleProvider

        provider = DefaultGatewayLifecycleProvider()
        assert provider.overnight_target() == "" and provider.overnight_busy() == ""
        assert provider.overnight_supported() is False

    @pytest.mark.parametrize(
        ("effect", "edition_supports", "applies"),
        [
            ("install", False, True),  # a managed venv that installs unattended
            ("notify", True, True),  # a policy provider whose edition restarts onto it
            ("notify", False, False),  # a checkout, pip or pipx
        ],
    )
    def test_the_switch_applies_where_the_night_can_act(
        self, routes, monkeypatch, effect, edition_supports, applies
    ):
        from kiro_crew.platform import update_capability

        routes.effect = SimpleNamespace(effect=effect, route=update_capability.AUTO_ROUTE_WHEEL)

        class _Edition:
            def overnight_supported(self):
                return edition_supports

        monkeypatch.setattr(
            "kiro_crew.platform.context.current_context",
            lambda: SimpleNamespace(gateway_lifecycle=_Edition()),
        )
        assert update_overnight.applies() is applies
        assert update_overnight.status_fields()["overnight_update_applies"] is applies

    def test_a_companion_without_the_methods_reads_as_nothing(self, monkeypatch):
        class _Old:
            def restart_launcher(self):
                return None

        monkeypatch.setattr(
            "kiro_crew.platform.context.current_context",
            lambda: SimpleNamespace(gateway_lifecycle=_Old()),
        )
        assert update_overnight._lifecycle_answer("overnight_target") == ""


class TestRelaunchFirst:
    @pytest.fixture
    def link(self, monkeypatch):
        from kiro_crew.dashboard.handlers import updates_verdict
        from kiro_crew.platform import update_capability

        knobs = SimpleNamespace(
            through_link=True,
            reattach=False,
            effect=SimpleNamespace(
                effect=update_capability.AUTO_EFFECT_INSTALL,
                route=update_capability.AUTO_ROUTE_WHEEL,
            ),
        )
        for key, value in {
            "check_status": "succeeded",
            "update_available": True,
            "channel_move_pending": False,
            "latest_version": "9.9.9",
        }.items():
            monkeypatch.setitem(updates_verdict._update_info, key, value)
        monkeypatch.setattr(update_capability, "auto_update_effect", lambda: knobs.effect)
        monkeypatch.setattr(
            "kiro_crew.platform.wheel_apply.relaunch_before_apply", lambda: knobs.through_link
        )
        monkeypatch.setattr(
            "kiro_crew.platform.wheel_apply.userns_reattach_needed",
            lambda version: knobs.reattach,
        )
        return knobs

    def test_an_offered_build_a_linked_gateway_cannot_build_needs_the_relaunch(self, link):
        assert update_overnight.relaunch_first("1.0.0") == "9.9.9"

    def test_a_build_that_would_detach_the_userns_profile_is_left_to_the_operator(self, link):
        link.reattach = True
        assert update_overnight.relaunch_first("1.0.0") == ""

    def test_a_version_no_tree_can_be_named_for_needs_none(self, link, monkeypatch):
        from kiro_crew.platform.wheel_engine import WheelUpdateError

        def refuse(version):
            raise WheelUpdateError("not a release version")

        monkeypatch.setattr("kiro_crew.platform.wheel_apply.userns_reattach_needed", refuse)
        assert update_overnight.relaunch_first("1.0.0") == ""

    def test_a_gateway_off_the_link_needs_none(self, link):
        link.through_link = False
        assert update_overnight.relaunch_first("1.0.0") == ""

    def test_a_route_that_does_not_build_needs_none(self, link):
        link.effect = SimpleNamespace(effect="notify", route="wheel")
        assert update_overnight.relaunch_first("1.0.0") == ""

    def test_nothing_offered_needs_none(self, link, monkeypatch):
        from kiro_crew.dashboard.handlers import updates_verdict

        monkeypatch.setitem(updates_verdict._update_info, "update_available", False)
        assert update_overnight.relaunch_first("1.0.0") == ""


# ── run_night ────────────────────────────────────────────────────────────────


def _state():
    return SimpleNamespace(_gateway_restart_in_progress=False, notify=lambda *a: None)


@pytest.fixture
def night(monkeypatch, tokyo_clock, tmp_path):
    """``run_night`` with every outside read stubbed; returns the knobs."""
    knobs = SimpleNamespace(
        desktop=False,
        enabled=True,
        waiting="9.9.9",
        busy=[""],
        refusal=None,
        target_refusal=None,
        restart=AsyncMock(return_value=True),
    )
    monkeypatch.setattr("kiro_crew.update_boot_apply.hosted_by_desktop", lambda: knobs.desktop)
    monkeypatch.setattr(update_overnight, "overnight_enabled", lambda: knobs.enabled)
    monkeypatch.setattr(update_overnight, "waiting_version", lambda running: knobs.waiting)
    knobs.relaunch_first = ""
    monkeypatch.setattr(update_overnight, "relaunch_first", lambda running: knobs.relaunch_first)
    monkeypatch.setattr(
        update_overnight, "_record_path", lambda: tmp_path / "overnight_update.json"
    )

    def busy(_state):
        return knobs.busy.pop(0) if len(knobs.busy) > 1 else knobs.busy[0]

    monkeypatch.setattr(update_overnight, "_busy", busy)
    monkeypatch.setattr("kiro_crew.update_ownership.restart_refusal", lambda: knobs.refusal)
    from kiro_crew.dashboard.handlers import updates

    async def target():
        return (None, "x", knobs.target_refusal)

    monkeypatch.setattr(updates, "_resolve_restart_target", target)
    monkeypatch.setattr(updates, "_restart_gateway", knobs.restart)
    knobs.record = tmp_path / "overnight_update.json"
    # Inside the night: the restart reads the window of the zone in force.
    tokyo_clock.now = _ts(2026, 12, 9, 0, 10, tz=TOKYO)
    return knobs


def _run_until(end: float, unresumable=None) -> str:
    """``run_night`` for a window ending at *end*, an epoch on the frozen test clock."""
    return asyncio.run(update_overnight.run_night(_state(), deadline=end, unresumable=unresumable))


def _run(end_hour: int = 6) -> str:
    return _run_until(_ts(2026, 12, 9, end_hour, 0, tz=TOKYO))


class TestRunNight:
    def test_a_gateway_on_the_stable_link_restarts_once_and_its_next_start_builds(
        self, night, monkeypatch
    ):
        # Started through crew-venv-current, it cannot build beside itself: the
        # night arms the update and restarts once; the next start applies it
        # before it serves (update_boot_apply), so running work is cut once.
        from kiro_crew import update_next_start

        armed = []
        monkeypatch.setattr(
            update_next_start,
            "arm",
            lambda version: armed.append(version) or SimpleNamespace(armed_at=1.0),
        )
        night.waiting = ""
        night.relaunch_first = "9.9.9"
        assert _run() == "restarted"
        assert armed == ["9.9.9"]
        record = json.loads(night.record.read_text())
        assert record["to"] == "9.9.9" and "relaunched" not in record
        # Still the same night after the start: nothing restarts again.
        assert _run() == "done_tonight"
        night.restart.assert_awaited_once()

    def test_a_relaunch_record_from_an_older_build_leaves_the_night_open(self, night):
        night.record.write_text(json.dumps({"night": "2026-12-09", "relaunched": "2026-12-09"}))
        assert _run() == "restarted"

    def test_a_refused_restart_takes_its_arm_back(self, night, monkeypatch):
        from kiro_crew import update_next_start

        monkeypatch.setattr(
            update_next_start, "arm", lambda version: SimpleNamespace(armed_at=42.0)
        )
        disarmed = []
        monkeypatch.setattr(update_next_start, "disarm", lambda at: disarmed.append(at))
        night.restart.return_value = False
        night.waiting = ""
        night.relaunch_first = "9.9.9"
        assert _run() == "refused"
        assert disarmed == [42.0]

    def test_a_channel_turn_nothing_resumes_is_waited_for(self, night, tokyo_clock):
        # A Slack thread nobody opened here: the restart waits for it, not cuts it.
        counts = [1, 1, 0]
        start = tokyo_clock.now
        outcome = _run_until(
            _ts(2026, 12, 9, 6, 0, tz=TOKYO),
            unresumable=lambda: counts.pop(0) if len(counts) > 1 else counts[0],
        )
        assert outcome == "restarted"
        assert tokyo_clock.now - start == 2 * update_overnight._GRACE_POLL_SECS

    def test_a_channel_turn_still_running_at_the_window_end_leaves_the_night(
        self, night, tokyo_clock
    ):
        outcome = _run_until(_ts(2026, 12, 9, 6, 0, tz=TOKYO), unresumable=lambda: 1)
        assert outcome == "channel_turns"
        night.restart.assert_not_awaited()
        assert not night.record.exists(), "the next night tries again"

    def test_a_zone_changed_before_the_night_ran_is_still_checked(self, night, zone_name):
        # The zone moved during the check, before run_night read it: 00:10 in
        # Tokyo is 15:10 UTC, daytime in the zone now in force.
        zone_name["zone"] = ("UTC", UTC)
        assert _run() == "window_closed"
        night.restart.assert_not_awaited()

    @pytest.mark.parametrize(
        ("new_zone", "outcome"), [("UTC", "window_closed"), ("Asia/Seoul", "restarted")]
    )
    def test_a_timezone_changed_during_the_wait_rechecks_the_window(
        self, night, tokyo_clock, zone_name, new_zone, outcome
    ):
        # 00:30 in Tokyo; a channel turn holds the restart while the person moves
        # the zone. 15:30 UTC is daytime there; Seoul shares Tokyo's night.
        tokyo_clock.now = _ts(2026, 12, 9, 0, 30, tz=TOKYO)
        counts = [1, 0]

        def unresumable() -> int:
            zone_name["zone"] = (new_zone, ZoneInfo(new_zone))
            return counts.pop(0) if len(counts) > 1 else counts[0]

        assert _run_until(_ts(2026, 12, 9, 6, 0, tz=TOKYO), unresumable=unresumable) == outcome
        assert night.restart.await_count == (outcome == "restarted")

    def test_an_offer_withdrawn_during_the_grace_does_not_restart(self, night, monkeypatch):
        # A channel switch while work settles: the check stops offering the staged build.
        def busy(_state):
            night.waiting = ""
            return "turns 1"

        monkeypatch.setattr(update_overnight, "_busy", busy)
        assert _run() == "changed"
        night.restart.assert_not_awaited()
        assert not night.record.exists()

    def test_idle_gateway_restarts_at_once(self, night, tokyo_clock):
        assert _run() == "restarted"
        night.restart.assert_awaited_once()
        assert tokyo_clock.sleeps == []

    def test_a_busy_gateway_restarts_after_the_grace_forced(self, night, tokyo_clock):
        night.busy = ["turns 1"]
        start = tokyo_clock.now
        assert _run() == "restarted"
        night.restart.assert_awaited_once()
        assert night.restart.await_args.kwargs["force"] is True
        assert tokyo_clock.now - start == update_overnight.GRACE_SECS

    def test_work_that_settles_inside_the_grace_stops_the_wait(self, night, tokyo_clock):
        night.busy = ["turns 1", "turns 1", ""]
        start = tokyo_clock.now
        assert _run() == "restarted"
        assert tokyo_clock.now - start == 2 * update_overnight._GRACE_POLL_SECS

    def test_a_refused_restart_spends_the_night_and_leaves_nothing_to_settle(self, night):
        night.restart.return_value = False
        assert _run() == "refused"
        record = json.loads(night.record.read_text())
        assert record["night"] == "2026-12-09" and "to" not in record
        night.restart.reset_mock()
        assert _run() == "done_tonight"
        night.restart.assert_not_awaited()

    def test_a_restart_refusal_ends_the_night(self, night):
        night.refusal = "the interpreter is gone"
        assert _run() == "refused"
        night.restart.assert_not_awaited()

    def test_a_target_refusal_ends_the_night(self, night):
        night.target_refusal = ("restart_launcher_invalid", "Cannot restart")
        assert _run() == "refused"
        night.restart.assert_not_awaited()

    def test_turned_off_during_the_grace_does_not_restart(self, night, monkeypatch):
        night.busy = ["turns 1"]
        answers = iter([True, False])
        monkeypatch.setattr(update_overnight, "overnight_enabled", lambda: next(answers))
        assert _run() == "off"
        night.restart.assert_not_awaited()

    def test_a_window_that_closed_during_the_grace_does_not_restart(self, night, tokyo_clock):
        night.busy = ["turns 1"]
        # The window ends 30 s into the 60 s grace.
        out = _run_until(tokyo_clock.now + 30)
        assert out == "window_closed"
        night.restart.assert_not_awaited()

    def test_switched_off_does_nothing(self, night):
        night.enabled = False
        assert _run() == "off"
        night.restart.assert_not_awaited()

    def test_desktop_hosted_gateway_leaves_it_to_the_app(self, night):
        night.desktop = True
        assert _run() == "desktop"

    def test_nothing_waiting_does_nothing(self, night):
        night.waiting = ""
        assert _run().startswith("nothing")
        night.restart.assert_not_awaited()

    def test_the_restart_is_recorded_before_it_runs(self, night):
        import kiro_crew

        seen = {}

        async def restart(state, **kw):
            seen.update(json.loads(night.record.read_text()))
            return True

        night.restart.side_effect = restart
        assert _run() == "restarted"
        assert seen["to"] == "9.9.9" and seen["from"] == kiro_crew.__version__
        assert seen["night"] == "2026-12-09"

    def test_at_most_one_restart_a_night(self, night):
        night.record.write_text(json.dumps({"night": "2026-12-09", "to": "9.9.8"}))
        assert _run() == "done_tonight"
        night.restart.assert_not_awaited()

    def test_a_version_that_did_not_come_in_is_not_tried_again(self, night):
        night.record.write_text(json.dumps({"night": "2026-12-08", "failed": ["9.9.9"]}))
        assert _run() == "failed_before"
        night.restart.assert_not_awaited()


class TestSettleLastNight:
    def test_a_restart_that_came_back_on_the_old_version_is_marked_once(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(update_overnight, "_record_path", lambda: tmp_path / "r.json")
        (tmp_path / "r.json").write_text(json.dumps({"night": "n", "from": "1.0", "to": "2.0"}))
        notes: list[tuple] = []
        state = SimpleNamespace(notify=lambda *a: notes.append(a))
        with patch("kiro_crew.__version__", "1.0"):
            assert asyncio.run(update_overnight.settle_last_night(state)) == "2.0"
            assert asyncio.run(update_overnight.settle_last_night(state)) == ""
        assert len(notes) == 1 and notes[0][0] == "update"
        assert json.loads((tmp_path / "r.json").read_text())["failed"] == ["2.0"]

    def test_a_restart_that_brought_the_version_in_is_not_a_failure(self, tmp_path, monkeypatch):
        monkeypatch.setattr(update_overnight, "_record_path", lambda: tmp_path / "r.json")
        (tmp_path / "r.json").write_text(json.dumps({"night": "n", "from": "1.0", "to": "2.0"}))
        notes: list[tuple] = []
        with patch("kiro_crew.__version__", "2.0"):
            assert (
                asyncio.run(
                    update_overnight.settle_last_night(
                        SimpleNamespace(notify=lambda *a: notes.append(a))
                    )
                )
                == ""
            )
        assert notes == []


# ── the coordinator runs the night after its check ───────────────────────────


def test_coordinator_runs_the_night_after_a_midnight_check():
    from kiro_crew.slack import gateway

    orch = object.__new__(gateway.GatewayOrchestrator)
    orch.dashboard_state = _state()
    order: list[str] = []
    checks = 0

    async def check() -> None:
        nonlocal checks
        checks += 1
        order.append("check")
        if checks == 3:
            raise asyncio.CancelledError

    async def run_night(state, *, deadline, unresumable):
        assert callable(unresumable)
        order.append(f"night:{deadline}")
        return "nothing"

    wakes = iter([123.0, None])
    orch._check_for_updates = check
    with (
        patch.object(update_overnight, "settle_last_night", AsyncMock(return_value="")),
        patch.object(
            update_overnight, "sleep_until_next", AsyncMock(side_effect=lambda d, **kw: next(wakes))
        ),
        patch.object(update_overnight, "run_night", run_night),
        pytest.raises(asyncio.CancelledError),
    ):
        asyncio.run(orch._run_update_checks())
    assert order == ["check", "check", "night:123.0", "check"]


def test_a_staging_build_put_off_in_the_night_keeps_that_night_for_its_retry():
    from kiro_crew.slack import gateway

    orch = object.__new__(gateway.GatewayOrchestrator)
    orch.dashboard_state = _state()
    order: list[str] = []
    checks = 0

    async def check() -> None:
        nonlocal checks
        checks += 1
        order.append("check")
        # The night's first check finds the build put off (another apply, memory preparing).
        orch._update_apply_deferred = checks == 2
        if checks == 4:
            raise asyncio.CancelledError

    async def run_night(state, *, deadline, unresumable):
        order.append(f"night:{deadline}")
        return "nothing"

    async def retry(delay, window_end):
        order.append(f"retry:{delay}")
        return window_end

    sleeps = []

    async def sleep_until_next(delay, **kw):
        sleeps.append(kw.get("handled"))
        return 123.0 if len(sleeps) == 1 else None

    orch._check_for_updates = check
    with (
        patch.object(update_overnight, "settle_last_night", AsyncMock(return_value="")),
        patch.object(update_overnight, "sleep_until_next", sleep_until_next),
        patch.object(update_overnight, "retry_in_window", retry),
        patch.object(update_overnight, "run_night", run_night),
        pytest.raises(asyncio.CancelledError),
    ):
        asyncio.run(orch._run_update_checks())
    retry_delay = orch._UPDATE_BUSY_RETRY_SECS
    assert order == [
        "check",
        "check",
        "night:123.0",
        f"retry:{retry_delay}",
        "check",
        "night:123.0",
        "check",
    ]
    # The night counts as handled only after the check that was not put off.
    assert sleeps == [None, 123.0]


def test_the_retry_inside_the_window_sleeps_its_delay_and_keeps_an_open_window(tokyo_clock):
    end = tokyo_clock.now + 1000
    assert asyncio.run(update_overnight.retry_in_window(300, end)) == end
    assert tokyo_clock.sleeps == [300]
    assert asyncio.run(update_overnight.retry_in_window(900, end)) is None


# ── the scheduler does not read the update prompts' record ─────────────────


def test_a_skip_record_does_not_block_the_unattended_build():
    from kiro_crew.platform import wheel_apply

    assert not hasattr(wheel_apply, "stop_put_off_applies")
    from kiro_crew import update_deferral

    assert not hasattr(update_deferral, "user_deferred_update")


# ── config: a new key, so an old false does not carry over ──────────────────


class TestOvernightUpdateKey:
    def test_absent_is_on(self):
        assert _load_from_dict({}).overnight_update is True

    def test_old_auto_update_false_does_not_turn_it_off(self):
        cfg = _load_from_dict({"auto_update": False})
        assert cfg.overnight_update is True
        # The old field stays for a release, for readers outside the core.
        assert cfg.auto_update is False

    def test_new_false_is_kept(self):
        assert _load_from_dict({"overnight_update": False}).overnight_update is False

    def test_new_false_survives_a_save_and_reload(self):
        cfg = _load_from_dict({"overnight_update": False, "auto_update": True})
        assert _load_from_dict(cfg.to_dict()).overnight_update is False

    def test_unreadable_value_reads_off(self):
        assert _load_from_dict({"overnight_update": "maybe"}).overnight_update is False

    def test_spelled_false_reads_off(self):
        assert _load_from_dict({"overnight_update": "false"}).overnight_update is False


def test_only_work_no_restart_record_covers_counts_as_unresumable():
    from kiro_crew import work_holders
    from kiro_crew.slack import gateway

    def task(done):
        return SimpleNamespace(done=lambda: done)

    orch = SimpleNamespace(
        dashboard_state=SimpleNamespace(_slots={"dashboard:open": object()}),
        _session_tasks={
            "dashboard:open": task(False),  # a chat page slot: its resume record covers it
            "slack:C1:171.2": task(False),  # a thread nobody opened here
            "slack:C1:171.3": task(True),  # finished
        },
        _in_flight_work_census=lambda: [
            work_holders.Holder(work_holders.CHANNEL_HANDLER),
            # A workflow run and a script cron: the next start fails or skips them.
            work_holders.Holder(work_holders.WORKFLOW),
            work_holders.Holder(work_holders.SCRIPT, "nightly"),
            work_holders.Holder(work_holders.TASK_RUNNER),
            work_holders.Holder(work_holders.TURN, "dashboard:open", turn=True),
        ],
        subagent_mgr=SimpleNamespace(
            _agents={
                # Parked on its spawn approval: nothing started, so nothing resumes it.
                "a1": SimpleNamespace(done=False, _awaiting_approval=True, _exec_started=None),
                # Running: subagent_restart_resume continues it.
                "a2": SimpleNamespace(done=False, _awaiting_approval=False, _exec_started=1.0),
                # Started and waiting on a tool approval: continued, and it asks again.
                "a4": SimpleNamespace(done=False, _awaiting_approval=True, _exec_started=1.0),
                "a3": SimpleNamespace(done=True, _awaiting_approval=True, _exec_started=None),
            }
        ),
    )
    # Bound on the orchestrator, so it runs on the gateway module's globals.
    assert gateway.GatewayOrchestrator._unresumable_work(orch) == 6
