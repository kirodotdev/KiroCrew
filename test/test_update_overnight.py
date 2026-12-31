"""The overnight update: when it fires, which zone it follows, and what guards its restart.

Covers :mod:`kiro_crew.update_overnight` and the ``overnight_update`` config key
that replaced ``auto_update`` (an old false does not carry over; a new false does).
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest
from config_loader_helpers import _load_from_dict

from kiro_crew import update_overnight
from kiro_crew.config import KiroCrewConfig
from kiro_crew.testing.wait import await_until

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

    def test_with_no_install_id_each_host_still_gets_its_own_seed(self, monkeypatch):
        seeds: list[str] = []

        class _Rng:
            def __init__(self, seed: str) -> None:
                seeds.append(seed)

            def random(self) -> float:
                return 0.5

        monkeypatch.setattr("kiro_crew.beacon.install_id", lambda create=True: "")
        monkeypatch.setattr(update_overnight, "_seeded_random", _Rng)
        monkeypatch.setattr("socket.gethostname", lambda: "host-a")
        update_overnight.jitter_secs()
        monkeypatch.setattr("socket.gethostname", lambda: "host-b")
        update_overnight.jitter_secs()
        assert seeds[0].startswith("host-a:") and seeds[1].startswith("host-b:")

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


class TestHeadlessWindowsDesktop:
    """The Windows desktop bundle with no desktop app hosting its gateway."""

    @pytest.fixture
    def desktop(self, monkeypatch):
        from kiro_crew.dashboard.handlers import updates_verdict
        from kiro_crew.platform import desktop_installer_update, update_capability

        knobs = SimpleNamespace(
            headless=True, provider=False, overridden=False, unattended=True, app=False
        )
        for key, value in {
            "check_status": "succeeded",
            "update_available": True,
            "channel_move_pending": False,
            "latest_version": "9.9.9",
        }.items():
            monkeypatch.setitem(updates_verdict._update_info, key, value)
        # What this install derives: a person's Update only, on no route.
        monkeypatch.setattr(
            update_capability,
            "auto_update_effect",
            lambda: SimpleNamespace(effect=update_capability.AUTO_EFFECT_NOTIFY, route=None),
        )
        monkeypatch.setattr(
            desktop_installer_update, "headless_desktop_install", lambda: knobs.headless
        )
        monkeypatch.setattr(
            desktop_installer_update, "provider_owns_updates", lambda: knobs.provider
        )
        monkeypatch.setattr(desktop_installer_update, "source_overridden", lambda: knobs.overridden)
        monkeypatch.setattr(desktop_installer_update, "desktop_app_running", lambda: knobs.app)
        knobs.local_refusal = None

        def local_checks(running):
            if knobs.local_refusal:
                raise desktop_installer_update.DesktopUpdateError(knobs.local_refusal, "refused")
            return None

        monkeypatch.setattr(desktop_installer_update, "local_checks", local_checks)
        powershell = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
        knobs.powershell_found = True

        def find_powershell():
            if not knobs.powershell_found:
                raise desktop_installer_update.DesktopUpdateError(
                    desktop_installer_update.ERR_SIGNATURE, "not found"
                )
            return powershell

        monkeypatch.setattr(desktop_installer_update, "_powershell", find_powershell)
        knobs.full_language = True
        try:
            from kiro_crew import powershell_language_mode
        except ImportError:  # prove.py runs these tests against the base, which has none
            pass
        else:
            monkeypatch.setattr(
                powershell_language_mode,
                "full_language",
                lambda path: path == powershell and knobs.full_language,
            )
        monkeypatch.setattr(
            "kiro_crew.platform.update_governance.unattended_apply_allowed",
            lambda: knobs.unattended,
        )
        monkeypatch.setattr(
            "kiro_crew.platform.context.current_context",
            lambda: SimpleNamespace(
                gateway_lifecycle=SimpleNamespace(overnight_supported=lambda: False)
            ),
        )
        return knobs

    def test_the_night_arms_the_offered_installer_and_the_switch_applies(self, desktop):
        assert update_overnight.relaunch_first("1.0.0") == "9.9.9"
        assert update_overnight.applies() is True

    @pytest.mark.parametrize(
        "knob",
        [
            "provider",  # a policy provider owns this host's updates
            "overridden",  # KIROCREW_CDN_BASE: the host's own `kirocrew update` approves it
        ],
    )
    def test_an_install_the_night_may_not_update_arms_nothing(self, desktop, knob):
        setattr(desktop, knob, True)
        assert update_overnight.relaunch_first("1.0.0") == ""
        assert update_overnight.applies() is False

    def test_a_policy_that_turned_unattended_applies_off_arms_nothing(self, desktop):
        desktop.unattended = False
        assert update_overnight.relaunch_first("1.0.0") == ""
        assert update_overnight.applies() is False

    def test_an_install_its_next_start_would_refuse_arms_nothing(self, desktop):
        # An all-users install under an account that is not an administrator: the
        # boot hand-off's own checks refuse it, so the night must not restart for it.
        from kiro_crew.platform import desktop_installer_update

        desktop.local_refusal = desktop_installer_update.ERR_ELEVATION
        assert update_overnight.relaunch_first("1.0.0") == ""
        assert update_overnight.applies() is False

    def test_a_powershell_outside_full_language_arms_nothing(self, desktop):
        # Constrained Language Mode: the next start's signature check refuses the
        # installer, so the night must not restart for it.
        desktop.full_language = False
        assert update_overnight.relaunch_first("1.0.0") == ""
        assert update_overnight.applies() is False

    def test_an_install_without_windows_powershell_arms_nothing(self, desktop):
        # The next start's signature check runs Windows PowerShell from System32.
        desktop.powershell_found = False
        assert update_overnight.relaunch_first("1.0.0") == ""
        assert update_overnight.applies() is False

    def test_the_local_checks_refuse_an_all_users_install_without_admin_rights(self, monkeypatch):
        from kiro_crew.platform import desktop_installer_update as desktop

        root = Path("C:/Programs/KiroCrew")
        monkeypatch.setattr(desktop, "_on_windows", lambda: True)
        monkeypatch.setattr(desktop, "install_dir", lambda: root)
        monkeypatch.setattr(desktop, "externally_managed", lambda r: False)
        monkeypatch.setattr(desktop, "source_refusal", lambda: None)
        monkeypatch.setattr(desktop, "desktop_channel", lambda v: "insider")
        monkeypatch.setattr(desktop, "pinned_publishers", lambda r: ("Signer",))
        monkeypatch.setattr(desktop, "install_scope", lambda r, entries: desktop.SCOPE_ALL_USERS)
        with pytest.raises(desktop.DesktopUpdateError) as caught:
            desktop.local_checks("1.0.0", is_admin=lambda: False)
        assert caught.value.code == desktop.ERR_ELEVATION
        assert desktop.local_checks("1.0.0", is_admin=lambda: True) == (
            root,
            "insider",
            ("Signer",),
            desktop.SCOPE_ALL_USERS,
        )

    def test_a_bundle_the_desktop_app_hosts_is_not_this_path(self, desktop):
        desktop.headless = False
        assert update_overnight.relaunch_first("1.0.0") == ""
        assert update_overnight.applies() is False

    def test_while_the_desktop_app_runs_the_night_arms_nothing(self, desktop):
        desktop.app = True
        assert update_overnight.relaunch_first("1.0.0") == ""

    def test_an_update_the_last_check_does_not_offer_arms_nothing(self, desktop, monkeypatch):
        from kiro_crew.dashboard.handlers import updates_verdict

        monkeypatch.setitem(updates_verdict._update_info, "channel_move_pending", True)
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

    def route(knob):
        # Like the real reads, one that finds nothing names a reason.
        def answer(running, why=None):
            value = getattr(knobs, knob)
            if not value and why is not None:
                why.append(f"no {knob}")
            return value

        return answer

    monkeypatch.setattr(update_overnight, "waiting_version", route("waiting"))
    knobs.relaunch_first = ""
    monkeypatch.setattr(update_overnight, "relaunch_first", route("relaunch_first"))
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


def _run_until(end: float, unresumable=None, state=None) -> str:
    """``run_night`` for a window ending at *end*, an epoch on the frozen test clock."""
    state = _state() if state is None else state
    return asyncio.run(update_overnight.run_night(state, deadline=end, unresumable=unresumable))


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
            "arm_if_unarmed",
            lambda version, **kw: armed.append((version, kw)) or SimpleNamespace(armed_at=1.0),
        )
        night.waiting = ""
        night.relaunch_first = "9.9.9"
        assert _run() == "restarted"
        assert armed == [("9.9.9", {"by": "overnight"})]
        record = json.loads(night.record.read_text())
        assert record["to"] == "9.9.9" and "relaunched" not in record
        # Still the same night after the start: nothing restarts again.
        assert _run() == "done_tonight"
        night.restart.assert_awaited_once()

    def test_a_relaunch_record_from_an_older_build_leaves_the_night_open(self, night):
        night.record.write_text(json.dumps({"night": "2026-12-09", "relaunched": "2026-12-09"}))
        assert _run() == "restarted"

    def test_a_record_write_that_fails_takes_its_arm_back(self, night, monkeypatch):
        from kiro_crew import update_next_start

        monkeypatch.setattr(
            update_next_start,
            "arm_if_unarmed",
            lambda version, **_kw: SimpleNamespace(armed_at=42.0),
        )
        disarmed = []
        monkeypatch.setattr(update_next_start, "disarm", lambda at: disarmed.append(at))

        def fail(_record):
            raise OSError("disk full")

        monkeypatch.setattr(update_overnight, "_write_record", fail)
        night.waiting = ""
        night.relaunch_first = "9.9.9"
        with pytest.raises(OSError):
            _run()
        assert disarmed == [42.0]
        night.restart.assert_not_awaited()

    def test_a_refused_restart_takes_its_arm_back(self, night, monkeypatch):
        from kiro_crew import update_next_start

        monkeypatch.setattr(
            update_next_start,
            "arm_if_unarmed",
            lambda version, **_kw: SimpleNamespace(armed_at=42.0),
        )
        disarmed = []
        monkeypatch.setattr(update_next_start, "disarm", lambda at: disarmed.append(at))
        night.restart.return_value = False
        night.waiting = ""
        night.relaunch_first = "9.9.9"
        assert _run() == "refused"
        assert disarmed == [42.0]

    def test_a_channel_turn_nothing_resumes_is_not_waited_for(self, night, tokyo_clock, caplog):
        # The night waits for nothing (the maintainer's ruling). A Slack thread nobody
        # opened here is cut, and the log says how much such work there was.
        with caplog.at_level("WARNING", logger=update_overnight.logger.name):
            outcome = _run_until(_ts(2026, 12, 9, 6, 0, tz=TOKYO), unresumable=lambda: 2)
        assert outcome == "restarted"
        assert tokyo_clock.sleeps == []
        assert "2 running item(s) no restart record resumes" in caplog.text

    def test_work_that_starts_before_admission_closes_does_not_hold_the_restart(self, night):
        counts = [1]
        events: list[str] = []
        state = _state()

        async def admit(*, force):
            events.append(f"admit force={force}")
            return SimpleNamespace(admitted=True, reason="")

        async def release():
            events.append("release")

        state._restart_admission = admit
        state._restart_release = release
        outcome = _run_until(
            _ts(2026, 12, 9, 6, 0, tz=TOKYO),
            unresumable=lambda: counts[0],
            state=state,
        )
        assert outcome == "restarted"
        assert events == ["admit force=True"]
        night.restart.assert_awaited_once_with(
            state, force=True, admission_held=True, overnight=True
        )

    def test_the_restart_runs_on_the_admission_the_night_took(self, night):
        state = _state()

        async def admit(*, force):
            return SimpleNamespace(admitted=True, reason="")

        state._restart_admission = admit
        outcome = _run_until(_ts(2026, 12, 9, 6, 0, tz=TOKYO), unresumable=lambda: 0, state=state)
        assert outcome == "restarted"
        night.restart.assert_awaited_once_with(
            state, force=True, admission_held=True, overnight=True
        )

    def test_an_admission_refused_spends_the_night_without_a_restart(self, night):
        state = _state()

        async def admit(*, force):
            return SimpleNamespace(admitted=False, reason="pause_held_elsewhere")

        state._restart_admission = admit
        outcome = _run_until(_ts(2026, 12, 9, 6, 0, tz=TOKYO), unresumable=lambda: 0, state=state)
        assert outcome == "refused"
        night.restart.assert_not_awaited()
        assert "to" not in json.loads(night.record.read_text())

    def test_an_unreadable_unresumable_count_does_not_hold_the_restart(self, night):
        def count() -> int:
            raise RuntimeError("census gone")

        assert _run_until(_ts(2026, 12, 9, 6, 0, tz=TOKYO), unresumable=count) == "restarted"

    def test_a_zone_changed_before_the_night_ran_is_still_checked(self, night, zone_name):
        # The zone moved during the check, before run_night read it: 00:10 in
        # Tokyo is 15:10 UTC, daytime in the zone now in force.
        zone_name["zone"] = ("UTC", UTC)
        assert _run() == "window_closed"
        night.restart.assert_not_awaited()

    @pytest.mark.parametrize(
        ("new_zone", "outcome"), [("UTC", "window_closed"), ("Asia/Seoul", "restarted")]
    )
    def test_a_timezone_changed_during_the_checks_rechecks_the_window(
        self, night, tokyo_clock, zone_name, monkeypatch, new_zone, outcome
    ):
        # 00:30 in Tokyo; the person moves the zone while the night reads the
        # census. 15:30 UTC is daytime there; Seoul shares Tokyo's night.
        tokyo_clock.now = _ts(2026, 12, 9, 0, 30, tz=TOKYO)

        def busy(_state) -> str:
            zone_name["zone"] = (new_zone, ZoneInfo(new_zone))
            return "turns 1"

        monkeypatch.setattr(update_overnight, "_busy", busy)
        assert _run_until(_ts(2026, 12, 9, 6, 0, tz=TOKYO)) == outcome
        assert night.restart.await_count == (outcome == "restarted")

    def test_an_offer_withdrawn_during_the_checks_does_not_restart(self, night, monkeypatch):
        # A channel switch while the night reads the census: the check stops
        # offering the staged build.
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

    def test_a_busy_gateway_restarts_at_once_forced(self, night, tokyo_clock):
        # No grace (the maintainer's ruling): the resume carries the running work.
        night.busy = ["turns 1"]
        assert _run() == "restarted"
        night.restart.assert_awaited_once()
        assert night.restart.await_args.kwargs["force"] is True
        assert tokyo_clock.sleeps == []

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

    def test_turned_off_during_the_checks_does_not_restart(self, night, monkeypatch):
        night.busy = ["turns 1"]
        answers = iter([True, False])
        monkeypatch.setattr(update_overnight, "overnight_enabled", lambda: next(answers))
        assert _run() == "off"
        night.restart.assert_not_awaited()

    def test_a_wake_past_the_windows_end_does_not_restart(self, night, tokyo_clock):
        night.busy = ["turns 1"]
        out = _run_until(tokyo_clock.now)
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

    def test_the_first_run_after_the_nights_restart_names_it_and_stops_looking(self, night):
        # The record the night's restart left, settled by the start it brought in.
        import kiro_crew

        running = kiro_crew.__version__
        night.record.write_text(
            json.dumps({"night": "2026-12-09", "from": "0.0.1", "to": running, "settled": True})
        )
        night.waiting = ""
        outcome = _run()
        assert outcome == f"restarted onto {running} tonight"
        assert update_overnight.look_again_tonight(outcome) is False
        night.restart.assert_not_awaited()

    def test_a_version_that_did_not_come_in_is_tried_again_the_next_night(self, night):
        # The night skips nothing it can do (the maintainer's ruling).
        night.record.write_text(json.dumps({"night": "2026-12-08", "failed": ["9.9.9"]}))
        assert _run() == "restarted"
        night.restart.assert_awaited_once()
        assert json.loads(night.record.read_text())["failed"] == ["9.9.9"]


class TestSettleLastNight:
    def test_a_restart_that_came_back_on_the_old_version_is_marked_once(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(update_overnight, "_record_path", lambda: tmp_path / "r.json")
        (tmp_path / "r.json").write_text(json.dumps({"night": "n", "from": "1.0", "to": "2.0"}))
        notes: list[tuple] = []
        state = SimpleNamespace(notify=lambda *a, **kw: notes.append((*a, kw)))
        with patch("kiro_crew.__version__", "1.0"):
            assert asyncio.run(update_overnight.settle_last_night(state)) == "2.0"
            assert asyncio.run(update_overnight.settle_last_night(state)) == ""
        assert len(notes) == 1 and notes[0][0] == "update"
        assert json.loads((tmp_path / "r.json").read_text())["failed"] == ["2.0"]
        # The bell reads it in the dashboard's language: the copy's English is the stored note.
        _, title, body, kw = notes[0]
        assert kw["i18n"] == {"id": "overnight_update_not_installed", "params": {"version": "2.0"}}
        assert kw["waits_on_person"] is True
        catalog = Path(__file__).parent.parent / "website/src/i18n/locales/en.manual.json"
        notes_copy = json.loads(catalog.read_text(encoding="utf-8"))["components"]["notifications"]
        for part, stored in (("title", title), ("body", body)):
            english = notes_copy["systemNote"][f"overnight_update_not_installed_{part}"]
            english = english.replace("{{productName}}", "Kiro Crew")
            assert english.replace("{{version}}", "2.0") == stored

    def test_a_restart_that_brought_the_version_in_is_not_a_failure(self, tmp_path, monkeypatch):
        monkeypatch.setattr(update_overnight, "_record_path", lambda: tmp_path / "r.json")
        (tmp_path / "r.json").write_text(json.dumps({"night": "n", "from": "1.0", "to": "2.0"}))
        notes: list[tuple] = []
        with patch("kiro_crew.__version__", "2.0"):
            assert (
                asyncio.run(
                    update_overnight.settle_last_night(
                        SimpleNamespace(notify=lambda *a, **kw: notes.append(a))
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
        # The deferred build's short retry keeps the window; the look the night
        # takes after it finds nothing again meets the window's end.
        return window_end if delay == orch._UPDATE_BUSY_RETRY_SECS else None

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
        f"retry:{update_overnight.RECHECK_SECS}",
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
    def test_absent_is_off(self):
        assert _load_from_dict({}).overnight_update is False
        assert KiroCrewConfig().overnight_update is False

    def test_new_true_turns_it_on(self):
        assert _load_from_dict({"overnight_update": True}).overnight_update is True

    def test_new_true_survives_a_save_and_reload(self):
        cfg = _load_from_dict({"overnight_update": True})
        assert _load_from_dict(cfg.to_dict()).overnight_update is True

    def test_old_auto_update_does_not_carry_over(self):
        cfg = _load_from_dict({"auto_update": True})
        assert cfg.overnight_update is False
        cfg = _load_from_dict({"auto_update": False})
        assert cfg.overnight_update is False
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


def _task(done):
    return SimpleNamespace(done=lambda: done)


def _turn(name=""):
    from kiro_crew import work_holders

    return work_holders.Holder(work_holders.TURN, name, turn=True)


def _orch(slots=None, census=(), live=None, cron_runs=()):
    slots = slots or {}
    count = len(slots) if live is None else live
    return SimpleNamespace(
        dashboard_state=SimpleNamespace(_slots=slots, live_slot_count=lambda: count),
        _in_flight_work_census=lambda: list(census),
        _cron_runs_holding=list(cron_runs),
        cron_svc=None,
    )


def _unresumable(orch) -> int:
    from kiro_crew.slack import gateway

    # Bound on the orchestrator, so it runs on the gateway module's globals.
    return gateway.GatewayOrchestrator._unresumable_work(orch)


def _chat(**fields):
    """A persistent chat page slot with a running, marked turn."""
    return SimpleNamespace(**{"_turn_in_flight_generation": 1, "task": _task(False), **fields})


def test_only_chat_turns_the_record_resumes_are_left_out():
    from kiro_crew import work_holders

    slots = {"open": _chat(key="open")}
    census = [
        # The chat page's turn: resumed.
        _turn("open"),
        # A channel thread nobody opened here: no slot, no name.
        _turn(""),
        work_holders.Holder(work_holders.CHANNEL_HANDLER),
        work_holders.Holder(work_holders.WORKFLOW),
        work_holders.Holder(work_holders.SCRIPT, "nightly"),
        work_holders.Holder(work_holders.TASK_RUNNER),
        work_holders.Holder(work_holders.UPDATE_BUILD, count=1),
        # Running sub-agent work: cut, then resumed or announced as interrupted.
        work_holders.Holder(work_holders.SUBAGENT, count=3),
        work_holders.Holder(work_holders.UNREADABLE, "provider"),
    ]
    # An agent cron run still going: the restart cancels it, nothing reruns it.
    orch = _orch(slots=slots, census=census, cron_runs=[_task(False), _task(True)])
    assert _unresumable(orch) == 1 + 1 + 1 + 1 + 1 + 1 + 1 + 1


def test_a_running_subagent_does_not_hold_the_night():
    from kiro_crew import work_holders

    # Its manager's pending work and its own session's turn (``subagent:<id>``).
    census = [
        work_holders.Holder(work_holders.SUBAGENT, count=1),
        work_holders.Holder(work_holders.SUBAGENT, turn=True),
    ]
    orch = _orch(census=census)
    orch.subagent_mgr = SimpleNamespace(restart_unresumable_count=0)
    assert _unresumable(orch) == 0


def test_sub_agent_work_only_this_process_holds_waits():
    orch = _orch()
    orch.subagent_mgr = SimpleNamespace(restart_unresumable_count=2)
    assert _unresumable(orch) == 2


def test_an_unreadable_subagent_count_waits():
    class _Broken:
        @property
        def restart_unresumable_count(self) -> int:
            raise RuntimeError("no state")

    orch = _orch()
    orch.subagent_mgr = _Broken()
    assert _unresumable(orch) == 1


def test_the_subagent_restart_count_leaves_out_only_the_running_runs():
    from kiro_crew.subagent import SubagentManager

    def _run(*, done=False, started=None, parent="dashboard:chat", memory="persistent"):
        return SimpleNamespace(
            done=done, _exec_started=started, parent_session_key=parent, memory_mode=memory
        )

    def _mgr(agents, tasks, *, running=0, queue=(), reports=(), watchers=None, writers=None):
        return SimpleNamespace(
            _agents=agents,
            _tasks=tasks,
            _running_count=running,
            _queue=list(queue),
            _report_tasks=list(reports),
            _followup_watchers=watchers or {},
            _reconcile_task=None,
            _abandoned_state_writers=writers or {},
        )

    # A run executing its turn: cut, then resumed or announced.
    running = _mgr({"r": _run(started=1.0)}, {"r": _task(False)}, running=1)
    assert SubagentManager.restart_unresumable_count.fget(running) == 0
    agents = {
        "r": _run(started=1.0),
        # Parked at its spawn approval, and done but still finishing.
        "parked": _run(),
        "finishing": _run(done=True, started=1.0),
    }
    tasks = {
        "r": _task(False),
        "parked": _task(False),
        "finishing": _task(False),
        "announce:x": _task(False),
    }
    held = _mgr(
        agents,
        tasks,
        running=2,
        queue=[{}],
        reports=[_task(False), _task(True)],
        # A follow-up accepted for the running run lives only in this process.
        watchers={"r": _task(False)},
        writers={"w": object()},
    )
    assert SubagentManager.restart_unresumable_count.fget(held) == 1 + 3 + 1 + 1 + 1
    # Executing, but with no record the next start reads (incognito) or no parent
    # to tell: neither resumed nor announced, so each waits.
    unannounced = _mgr(
        {"inc": _run(started=1.0, memory="incognito"), "orphan": _run(started=1.0, parent="")},
        {"inc": _task(False), "orphan": _task(False)},
        running=2,
    )
    assert SubagentManager.restart_unresumable_count.fget(unannounced) == 2


def test_a_cron_run_waiting_out_its_jitter_waits():
    # Claimed but not yet at the callback: no fire task and no census holder.
    orch = _orch()
    orch.cron_svc = SimpleNamespace(claimed_run_count=lambda: 1)
    assert _unresumable(orch) == 1


def test_the_cron_service_counts_a_claimed_run_from_its_claim():
    from kiro_crew.cron import CronService
    from kiro_crew.cron_service.service import run_registry

    assert CronService.claimed_run_count is run_registry.claimed_run_count
    assert run_registry.claimed_run_count(SimpleNamespace(_claims={})) == 0
    assert run_registry.claimed_run_count(SimpleNamespace(_claims={"j1": object()})) == 1


def test_a_cron_fire_mid_send_waits():
    # A notify-only reminder sending its message: never in an agent dispatch,
    # but the fire's task is in flight, and a restart would cancel the send.
    orch = _orch()
    orch._cron_fires_in_flight = [_task(False), _task(True)]
    assert _unresumable(orch) == 1


def test_the_restart_counts_as_cut_only_once_it_closes_sessions():
    import inspect

    from kiro_crew.dashboard.handlers import updates_apply

    source = inspect.getsource(updates_apply._restart_gateway)
    closing = source.index("update_ownership.restart_closing_sessions()")
    assert source.index("await stop_cron_before_restart(") < closing
    assert closing < source.index("await restart_resume.record_running_slots(state)")


def test_a_cron_fire_is_in_flight_from_start_to_end():
    from kiro_crew.work_holders import track

    async def main() -> None:
        in_flight: set = set()
        entered, release = asyncio.Event(), asyncio.Event()

        async def send():
            entered.set()
            await release.wait()
            raise OSError("send failed")

        task = asyncio.create_task(track(in_flight, send()))
        await await_until(entered, what="the held work to start")
        assert in_flight == {task}
        release.set()
        with pytest.raises(OSError):
            await await_until(task, what="the night to end")
        assert in_flight == set()

    asyncio.run(main())


def _reminder_gateway(closed: bool):
    from unittest.mock import MagicMock

    from kiro_crew.cron import CronJob, CronSchedule
    from kiro_crew.slack.gateway import GatewayOrchestrator

    gw = GatewayOrchestrator.__new__(GatewayOrchestrator)
    gw.sessions = MagicMock()
    gw.sessions.admission_closed = closed
    gw.dashboard_state = None
    gw.subagent_mgr = None
    gw._cron_injecting = {}
    gw._cron_runs_holding = set()
    gw._no_crons = False
    job = CronJob(
        id="r1",
        name="remind",
        message="stand up",
        notify_only=True,
        schedule=CronSchedule(kind="every", every_secs=60),
    )
    return gw, job


def _fire(gw, job, deliver) -> tuple[object, list]:
    captured: list = []

    async def create(on_job=None, **_kw):
        from unittest.mock import MagicMock

        captured.append(on_job)
        svc = MagicMock()
        svc.start = AsyncMock()
        svc.quarantined_store = None
        return svc

    async def main():
        with (
            patch("kiro_crew.slack.gateway.CronService.create", new=create),
            patch.object(type(gw), "_deliver_cron_reminder", deliver),
        ):
            await gw._init_cron(arm=False)
            return await captured[0](job)

    return asyncio.run(main()), captured


def test_a_reminder_mid_send_is_in_flight():
    gw, job = _reminder_gateway(closed=False)
    seen: list = []

    async def deliver(self, job):
        seen.append(set(self._cron_fires_in_flight))
        return "sent"

    result, _ = _fire(gw, job, deliver)
    assert result == "sent"
    assert len(seen[0]) == 1 and gw._cron_fires_in_flight == set()


def test_a_reminder_does_not_start_once_admission_is_closed():
    gw, job = _reminder_gateway(closed=True)

    async def deliver(self, job):
        raise AssertionError("a reminder started after the restart closed admission")

    result, _ = _fire(gw, job, deliver)
    assert result is None


def test_a_held_resume_of_a_chat_the_record_does_not_resume_waits(monkeypatch):
    # A resume-all continuation still held behind its bound runs no turn, so
    # no census holder names it.
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_resume_all.waiting_names", lambda state: {"incognito"}
    )
    held = SimpleNamespace(_turn_in_flight_generation=0, key="incognito", memory_mode="incognito")
    assert _unresumable(_orch(slots={"incognito": held})) == 1


def test_a_one_request_chat_completion_waits():
    # POST /v1/chat/completions: the record may resume its chat, but not the
    # HTTP response its caller waits for.
    oai = _chat(key="oai-chatcmpl-1", _dashboard_card_exempt=True)
    page = _chat(key="page")
    orch = _orch(
        slots={"oai-chatcmpl-1": oai, "page": page}, census=[_turn("oai-chatcmpl-1"), _turn("page")]
    )
    assert _unresumable(orch) == 2


def test_a_resumed_chat_with_a_long_key_is_still_subtracted():
    # A Bot DM thread on a private memory store has a key past the holder's
    # name cap: its census holder carries the cut name.
    from kiro_crew import work_holders
    from kiro_crew.members import DM_SLOT_MODE

    key = "member-a-bot.memory-member-12345678-" + "a" * 32
    dm = _chat(key=key, mode=DM_SLOT_MODE)
    turn = work_holders.Holder(work_holders.TURN, key, turn=True)
    assert turn.name != key
    assert _unresumable(_orch(slots={key: dm}, census=[turn])) == 0


def test_a_lost_chat_sharing_a_cut_name_keeps_both_waiting():
    from kiro_crew import work_holders

    prefix = "chat-" + "x" * 70
    kept = _chat(key=prefix + "-kept")
    lost = _chat(key=prefix + "-lost", memory_mode="incognito")
    slots = {prefix + "-kept": kept, prefix + "-lost": lost}
    census = [work_holders.Holder(work_holders.TURN, n, turn=True) for n in slots]
    assert census[0].name == census[1].name
    # Both census turns wait, and the incognito chat waits as a cut chat too.
    assert _unresumable(_orch(slots=slots, census=census)) == 3


def test_an_unknown_kind_of_work_waits():
    # A kind this code has never heard of: nothing proves it resumes, so it waits.
    from kiro_crew import work_holders

    unknown = work_holders.Holder("some_new_kind", "open", count=2)
    assert _unresumable(_orch(slots={"open": _chat(key="open")}, census=[unknown])) == 2


def test_a_chat_turn_the_record_does_not_resume_waits():
    from kiro_crew.members import DM_SLOT_MODE

    slots = {
        "app": _chat(key="app", mode="my-app"),
        "incognito": _chat(key="incognito", memory_mode="incognito"),
        "resp-1": _chat(key="resp-1", _dashboard_card_exempt=True),
        # Its task runs, but it has not set its marker: the record does not name it.
        "early": _chat(key="early", _turn_in_flight_generation=0),
        "dm": _chat(key="dm", mode=DM_SLOT_MODE),
        "page": _chat(key="page", mode="orchestrator"),
    }
    census = [_turn(name) for name in slots]
    # Each of the four waits twice: by its census holder and as a cut chat.
    assert _unresumable(_orch(slots=slots, census=census)) == 8


def test_past_the_restore_budget_no_chat_is_proven_to_resume():
    from kiro_crew.dashboard.slot_retention import RESTORE_SLOT_BUDGET

    orch = _orch(
        slots={"open": _chat(key="open")}, census=[_turn("open")], live=RESTORE_SLOT_BUDGET
    )
    # Its census holder and the cut chat both wait.
    assert _unresumable(orch) == 2


class TestTheNightsArm:
    @pytest.fixture
    def relaunch(self, night):
        night.waiting = ""
        night.relaunch_first = "9.9.9"
        return night

    def test_a_person_s_arm_of_the_same_version_is_never_stamped_or_dropped(self, relaunch):
        from kiro_crew import update_next_start

        mine = update_next_start.arm("9.9.9")
        relaunch.restart.return_value = False
        assert _run() == "refused"
        state = update_next_start.read()
        assert state.armed and state.armed_at == mine.armed_at

    def test_a_person_s_arm_of_another_version_leaves_the_night_to_them(self, relaunch):
        from kiro_crew import update_next_start

        mine = update_next_start.arm("9.9.8")
        assert _run() == "armed"
        relaunch.restart.assert_not_awaited()
        assert update_next_start.read().armed_at == mine.armed_at

    def test_a_cancel_during_the_arm_write_takes_the_arm_back(self, relaunch, monkeypatch):
        from kiro_crew import update_next_start

        gate = _Gate()
        real = update_next_start.arm_if_unarmed

        def slow_arm(version, **kw):
            gate.hold()
            return real(version, **kw)

        monkeypatch.setattr(update_next_start, "arm_if_unarmed", slow_arm)
        _cancel_once(gate, _DEADLINE)
        assert not update_next_start.read().armed
        assert not relaunch.record.exists()
        relaunch.restart.assert_not_awaited()

    def test_a_cancel_during_the_attempt_write_leaves_no_attempt(self, relaunch, monkeypatch):
        from kiro_crew import update_next_start

        gate = _Gate()
        real = update_overnight._write_record

        def slow_write(record):
            if "to" in record:
                gate.hold()
            real(record)

        monkeypatch.setattr(update_overnight, "_write_record", slow_write)
        _cancel_once(gate, _DEADLINE)
        record = json.loads(relaunch.record.read_text())
        # Spent, but no attempt for the next start to read as a failed install.
        assert record["night"] == "2026-12-09" and "to" not in record
        assert not update_next_start.read().armed

    @pytest.mark.parametrize(
        ("step", "kept"), [("none", False), ("committed", False), ("closing", True)]
    )
    def test_a_cancel_inside_the_restart_takes_back_unless_sessions_were_closing(
        self, relaunch, step, kept
    ):
        # "committed": past the restart's last refusal but before it closed any
        # session (it is still stopping the cron service). The work is not cut
        # yet, so the night's arm and attempt must not outlive the cancel.
        from kiro_crew import update_next_start, update_ownership

        gate = _Gate()

        async def restart(*_a, **_k):
            if step != "none":
                update_ownership.restart_committed()
            if step == "closing":
                update_ownership.restart_closing_sessions()
            gate.enter()
            await asyncio.Event().wait()

        relaunch.restart.side_effect = restart
        _cancel_once(gate, _DEADLINE)
        record = json.loads(relaunch.record.read_text())
        # Past its point of no return the next start settles both.
        assert update_next_start.read().armed is kept
        assert ("to" in record) is kept

    def test_a_cancel_during_the_last_count_reopens_the_admission(self, relaunch):
        from kiro_crew import update_next_start

        gate = _Gate()
        events: list[str] = []
        state = _state()

        async def admit(*, force):
            events.append("admit")
            return SimpleNamespace(admitted=True, reason="")

        async def release():
            events.append("release")

        state._restart_admission = admit
        state._restart_release = release

        async def count():
            if events:
                gate.enter()
                await asyncio.Event().wait()
            return 0

        _cancel_once(gate, _DEADLINE, state=state, unresumable=count)
        assert events == ["admit", "release"]
        assert not update_next_start.read().armed
        relaunch.restart.assert_not_awaited()


class TestTheHeadlessDesktopNightStagesFirst:
    """The night fetches and verifies the installer before it arms, while the gateway serves."""

    @pytest.fixture
    def headless(self, night, monkeypatch):
        from kiro_crew.platform import desktop_installer_update as desktop

        night.waiting = ""
        night.relaunch_first = "9.9.9"
        night.prepared = []
        night.stage_refusal = None
        monkeypatch.setattr("kiro_crew.update_boot_apply._headless_desktop", lambda: True)

        async def prepare(running, *, expected_version=None):
            night.prepared.append(expected_version)
            if night.stage_refusal is not None:
                raise night.stage_refusal
            return SimpleNamespace()

        monkeypatch.setattr(desktop, "prepare", prepare)
        return night

    def test_an_installer_the_next_start_would_refuse_restarts_nothing(self, headless, caplog):
        from kiro_crew import update_next_start
        from kiro_crew.platform import desktop_installer_update as desktop

        headless.stage_refusal = desktop.DesktopUpdateError(
            desktop.ERR_FEED_UNREACHABLE, "The release feed answered HTTP 503."
        )
        with caplog.at_level("WARNING", logger=update_overnight.logger.name):
            assert _run() == "refused"
        assert headless.prepared == ["9.9.9"]
        headless.restart.assert_not_awaited()
        state = update_next_start.read()
        assert not state.armed
        # Where the start's own refusal shows: the About page reads it.
        assert state.pending_apply_error == "The release feed answered HTTP 503."
        assert not headless.record.exists()
        assert "The release feed answered HTTP 503." in caplog.text

    def test_a_refusal_leaves_a_person_s_arm_as_it_is(self, headless):
        from kiro_crew import update_next_start
        from kiro_crew.platform import desktop_installer_update as desktop

        mine = update_next_start.arm("9.9.8")
        headless.stage_refusal = desktop.DesktopUpdateError(desktop.ERR_DIGEST, "mismatch")
        assert _run() == "refused"
        state = update_next_start.read()
        assert state.armed_at == mine.armed_at and state.armed_version == "9.9.8"
        assert state.pending_apply_error == ""
        headless.restart.assert_not_awaited()

    def test_a_staged_installer_is_armed_and_restarted_onto(self, headless):
        from kiro_crew import update_next_start

        assert _run() == "restarted"
        assert headless.prepared == ["9.9.9"]
        assert update_next_start.read().armed_version == "9.9.9"


def test_a_cancel_waiting_on_failed_work_still_cancels():
    async def main() -> None:
        entered, release = asyncio.Event(), asyncio.Event()

        async def work():
            entered.set()
            await release.wait()
            raise OSError("unreadable")

        task = asyncio.create_task(update_overnight._to_end(work()))
        await await_until(entered, what="the held work to start")
        task.cancel()
        await asyncio.sleep(0)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await await_until(task, what="the night to end")

    asyncio.run(main())


class _Gate:
    """Holds a stubbed step of the night until the test has cancelled it."""

    def __init__(self) -> None:
        import threading

        self.loop: asyncio.AbstractEventLoop | None = None
        self.entered: asyncio.Event | None = None
        self.release = threading.Event()

    def enter(self) -> None:
        """Say the step is reached; safe from the loop and from a worker thread."""
        assert self.loop is not None and self.entered is not None
        self.loop.call_soon_threadsafe(self.entered.set)

    def hold(self) -> None:
        """On a worker thread: say the step is reached, then wait for the cancel."""
        self.enter()
        assert self.release.wait(5)


def _cancel_once(gate: _Gate, end: float, state=None, unresumable=None) -> None:
    """Run the night, cancel it once *gate* is entered, then let the held step go on."""
    state = _state() if state is None else state

    async def main(end: float) -> None:
        gate.loop = asyncio.get_running_loop()
        gate.entered = asyncio.Event()
        task = asyncio.create_task(
            update_overnight.run_night(state, deadline=end, unresumable=unresumable)
        )
        await await_until(gate.entered, what="the held step to start")
        task.cancel()
        gate.release.set()
        with pytest.raises(asyncio.CancelledError):
            await await_until(task, what="the night to end")

    asyncio.run(main(end))


_DEADLINE = _ts(2026, 12, 9, 6, 0, tz=TOKYO)
