"""Behaviour coverage for the bell note an installed app's new version produces.

The listing that feeds this runs again on every dashboard load, so the property
worth holding is that one published version produces at most one note: a
pre-existing backlog is adopted rather than announced, a listing that merely
LACKS a row does not forget it, and a ledger that cannot be written sends
nothing. Delivery is checked to run on the event loop, where the notification
coordinator's FIFO executor owns persistence.
"""

from __future__ import annotations

import json
import logging
import threading
from contextlib import contextmanager
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from windows_sim import (
    atomic_write_retries_as_on_windows,
    read_sharing_violation,
    read_text_sharing_violation,
)

from kiro_crew.apps import update_notify
from kiro_crew.notifications.bus import SYSTEM_CHANNELS, payload_from_legacy


class FakeState:
    """Records what reached ``state.notify``, the thread it ran on, and can fail."""

    def __init__(self, fail_for: set[str] | None = None) -> None:
        self.notes: list[dict[str, Any]] = []
        self.threads: list[int] = []
        self._fail_for = fail_for or set()

    def notify(self, kind: str, title: str, body: str, **kwargs: Any) -> None:
        self.threads.append(threading.get_ident())
        app = (kwargs.get("meta") or {}).get("app", "")
        if app in self._fail_for:
            raise RuntimeError(f"delivery refused for {app}")
        self.notes.append({"kind": kind, "title": title, "body": body, **kwargs})

    @property
    def apps_notified(self) -> list[str]:
        return [(n.get("meta") or {}).get("app") for n in self.notes]


def row(
    name: str = "demo",
    *,
    version: Any = "1.1.0",
    installed_version: str = "1.0.0",
    installed: bool = True,
    update_available: bool = True,
    lifecycle: str = "gateway",
    enabled: bool = True,
    **extra: Any,
) -> dict[str, Any]:
    """A listing row as ``_enrich_with_install_status`` leaves it."""
    return {
        "name": name,
        "version": version,
        "installedVersion": installed_version,
        "installed": installed,
        "updateAvailable": update_available,
        "lifecycle": lifecycle,
        "enabled": enabled,
        **extra,
    }


@pytest.fixture(name="ledger")
def ledger_fixture(tmp_path, monkeypatch):
    """Redirect the ledger to a temp data home (never the real one)."""
    monkeypatch.setattr(update_notify, "config_dir", lambda: tmp_path)
    return tmp_path / update_notify.LEDGER_FILENAME


def _seed(ledger, versions: dict[str, str]) -> None:
    ledger.write_text(json.dumps(versions), encoding="utf-8")


def announce(rows: list[Any], state: FakeState | None = None) -> FakeState:
    """Both halves, the way the route runs them, for the cases about content."""
    state = state or FakeState()
    update_notify.deliver_app_update_notes(state, update_notify.prepare_app_update_notes(rows))
    return state


class TestFirstObservation:
    def test_nothing_is_announced_on_the_first_run(self, ledger):
        assert update_notify.prepare_app_update_notes([row(), row("other")]) == []

    def test_the_backlog_is_recorded_so_it_stays_quiet(self, ledger):
        update_notify.prepare_app_update_notes([row(version="1.1.0")])
        assert json.loads(ledger.read_text()) == {"demo": "1.1.0"}
        assert update_notify.prepare_app_update_notes([row(version="1.1.0")]) == []

    def test_an_empty_ledger_is_not_a_first_run(self, ledger):
        """A real record of "nothing outstanding" must still announce."""
        _seed(ledger, {})
        assert announce([row()]).apps_notified == ["demo"]


class TestOncePerVersion:
    def test_a_new_version_announces_exactly_once(self, ledger):
        update_notify.prepare_app_update_notes([row(version="1.1.0")])  # adopt
        state = FakeState()
        announce([row(version="1.2.0")], state)
        announce([row(version="1.2.0")], state)
        assert state.apps_notified == ["demo"]

    def test_each_further_version_announces_again(self, ledger):
        update_notify.prepare_app_update_notes([row(version="1.0.1")])  # adopt
        state = FakeState()
        for version in ("1.1.0", "1.2.0", "1.3.0"):
            announce([row(version=version)], state)
        assert [n["meta"]["latestVersion"] for n in state.notes] == ["1.1.0", "1.2.0", "1.3.0"]

    def test_several_apps_each_get_their_own_note(self, ledger):
        _seed(ledger, {})
        assert announce([row("alpha"), row("beta"), row("gamma")]).apps_notified == [
            "alpha",
            "beta",
            "gamma",
        ]


class TestALedgerIsNotForgottenByAnAbsentRow:
    """A listing can lack a row for reasons that say nothing about the app."""

    def test_a_row_missing_from_one_listing_is_still_announced_only_once(self, ledger):
        _seed(ledger, {})
        state = FakeState()
        announce([row(version="1.1.0")], state)
        announce([], state)  # the row is absent from this listing
        announce([row(version="1.1.0")], state)  # and back on the next
        assert state.apps_notified == ["demo"]

    def test_an_absent_row_keeps_its_entry(self, ledger):
        _seed(ledger, {"demo": "1.1.0"})
        update_notify.prepare_app_update_notes([row("other", update_available=False)])
        assert json.loads(ledger.read_text())["demo"] == "1.1.0"


class TestLedgerUpkeep:
    def test_an_app_updated_to_the_recorded_version_leaves_the_ledger(self, ledger):
        _seed(ledger, {"demo": "1.1.0"})
        update_notify.prepare_app_update_notes(
            [row(installed_version="1.1.0", update_available=False)]
        )
        assert json.loads(ledger.read_text()) == {}

    def test_an_uninstalled_app_leaves_the_ledger(self, ledger):
        _seed(ledger, {"demo": "1.1.0"})
        update_notify.prepare_app_update_notes([row(installed=False, update_available=False)])
        assert json.loads(ledger.read_text()) == {}

    def test_an_app_still_behind_keeps_its_entry(self, ledger):
        _seed(ledger, {"demo": "1.1.0"})
        update_notify.prepare_app_update_notes([row(update_available=False)])
        assert json.loads(ledger.read_text()) == {"demo": "1.1.0"}

    def test_a_corrupt_ledger_announces_rather_than_adopting_silently(self, ledger):
        ledger.write_text("{not json", encoding="utf-8")
        assert announce([row()]).apps_notified == ["demo"]

    @pytest.mark.parametrize("payload", ['["demo"]', '"demo"', "42"])
    def test_a_ledger_of_the_wrong_shape_announces(self, ledger, payload):
        ledger.write_text(payload, encoding="utf-8")
        assert announce([row()]).apps_notified == ["demo"]


class TestPersistBeforePublish:
    def test_an_unwritable_ledger_sends_nothing(self, ledger, monkeypatch):
        """Otherwise every later listing reads the stale ledger and announces again."""
        _seed(ledger, {})

        def _full(*a: Any, **k: Any) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(update_notify, "atomic_write", _full)
        assert update_notify.prepare_app_update_notes([row()]) == []

    def test_an_unwritable_ledger_never_sends_on_later_listings_either(self, ledger, monkeypatch):
        _seed(ledger, {})

        def _full(*a: Any, **k: Any) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(update_notify, "atomic_write", _full)
        for _ in range(3):
            assert update_notify.prepare_app_update_notes([row()]) == []

    def test_the_ledger_is_read_and_written_under_its_lock(self, ledger, monkeypatch):
        """Concurrent listings must not each write back their own stale view.

        Probes from a second descriptor at the moment of the read and of the
        write: a contended non-blocking acquire there proves the whole
        read-modify-write is one locked transaction, not two locked halves.
        """
        _seed(ledger, {"other": "2.0.0"})
        held: list[bool] = []

        def _probe() -> None:
            with update_notify.open_lock_file(update_notify._ledger_lock_path()) as fd:
                try:
                    with update_notify.file_lock(fd, exclusive=True, wait=False):
                        held.append(False)
                except OSError:
                    held.append(True)

        read, write = update_notify._read_ledger, update_notify._write_ledger

        def _read() -> dict[str, str] | None:
            _probe()
            return read()

        def _write(versions: dict[str, str]) -> bool:
            _probe()
            return write(versions)

        monkeypatch.setattr(update_notify, "_read_ledger", _read)
        monkeypatch.setattr(update_notify, "_write_ledger", _write)
        assert len(update_notify.prepare_app_update_notes([row()])) == 1
        assert held == [True, True]
        assert json.loads(ledger.read_text()) == {"demo": "1.1.0", "other": "2.0.0"}

    def test_a_lock_that_cannot_be_taken_sends_and_writes_nothing(self, ledger, monkeypatch):
        """Fail closed: proceeding unserialized is the lost update the lock exists for."""
        _seed(ledger, {})

        def _refused(*a: Any, **k: Any) -> Any:
            raise OSError("lock held")

        monkeypatch.setattr(update_notify, "file_lock", _refused)
        assert update_notify.prepare_app_update_notes([row()]) == []
        assert json.loads(ledger.read_text()) == {}

    def test_a_failed_delivery_is_not_retried(self, ledger):
        """The ledger is written first: a hiccup loses one note, never repeats it."""
        _seed(ledger, {})
        announce([row()], FakeState(fail_for={"demo"}))
        assert json.loads(ledger.read_text()) == {"demo": "1.1.0"}
        assert announce([row()]).notes == []

    def test_one_app_failing_does_not_stop_the_others(self, ledger):
        _seed(ledger, {})
        state = announce([row("alpha"), row("beta"), row("gamma")], FakeState(fail_for={"beta"}))
        assert state.apps_notified == ["alpha", "gamma"]

    def test_a_broken_row_shape_never_raises(self, ledger):
        _seed(ledger, {})
        assert update_notify.prepare_app_update_notes(["not a row", 7, None]) == []


_ANNOUNCED = {"alpha": "1.1.0", "beta": "2.0.0", "gamma": "3.1.0"}
#: gamma's row is missing from this listing, as while its registry is unreachable.
_LISTING = [row("alpha"), row("beta", version="2.0.0", installed_version="1.9.0")]
_GAMMA_BACK = row("gamma", version="3.1.0", installed_version="3.0.0")


@contextmanager
def _ledger_held(times: int):
    """Another program holds the ledger (Windows): its first *times* reads are refused.

    Both reads fault, bytes and text, so the old text read sees the hold too.
    """
    name = update_notify.LEDGER_FILENAME
    with (
        atomic_write_retries_as_on_windows(),
        read_sharing_violation(match=name, times=times),
        read_text_sharing_violation(match=name, times=times),
    ):
        yield


class TestAHeldLedger:
    """A refused read is not an empty ledger: nothing is announced again or forgotten."""

    def test_a_hold_on_the_first_read_is_waited_out(self, ledger):
        # beta is pending and not announced yet, so only a read that got through
        # announces it, and only it.
        _seed(ledger, {"alpha": "1.1.0", "gamma": "3.1.0"})
        with _ledger_held(times=1):
            assert announce(_LISTING).apps_notified == ["beta"]
        assert json.loads(ledger.read_text()) == _ANNOUNCED

    def test_a_hold_past_the_retry_announces_nothing_and_says_so(self, ledger, caplog):
        caplog.set_level(logging.WARNING, logger=update_notify.__name__)
        _seed(ledger, _ANNOUNCED)
        with _ledger_held(times=10_000):
            assert announce(_LISTING).notes == []
        assert json.loads(ledger.read_text()) == _ANNOUNCED
        named = [
            r
            for r in caplog.records
            if r.name == update_notify.__name__ and update_notify.LEDGER_FILENAME in r.getMessage()
        ]
        assert len(named) == 1

    def test_after_the_hold_no_app_is_announced_again(self, ledger):
        _seed(ledger, _ANNOUNCED)
        with _ledger_held(times=10_000):
            announce(_LISTING)
        assert announce(_LISTING).notes == []
        assert announce([*_LISTING, _GAMMA_BACK]).notes == []

    def test_a_missing_ledger_still_adopts_the_backlog(self, ledger):
        with atomic_write_retries_as_on_windows():
            assert announce(_LISTING).notes == []
        assert json.loads(ledger.read_text()) == {"alpha": "1.1.0", "beta": "2.0.0"}

    @pytest.mark.parametrize("raw", [b"{not json", b"\xff"])
    def test_a_corrupt_ledger_still_announces(self, ledger, raw):
        ledger.write_bytes(raw)
        with atomic_write_retries_as_on_windows():
            assert announce(_LISTING).apps_notified == ["alpha", "beta"]


class TestWhatIsNeverAnnounced:
    @pytest.mark.parametrize(
        "row_kwargs",
        [
            {"installed": False},
            {"update_available": False},
            {"lifecycle": "app"},
            {"lifecycle": "locked"},
            {"enabled": False},
        ],
        ids=["not-installed", "no-update", "self-managed", "locked", "disabled"],
    )
    def test_a_row_the_store_cannot_update(self, ledger, row_kwargs):
        _seed(ledger, {})
        assert update_notify.prepare_app_update_notes([row(**row_kwargs)]) == []

    @pytest.mark.parametrize(
        "bad", [None, "", 7, ["1.0.0"], "latest", "9.0.0-SECURITY ALERT: reinstall now"]
    )
    def test_a_published_version_that_is_not_a_version(self, ledger, bad):
        _seed(ledger, {})
        assert update_notify.prepare_app_update_notes([row(version=bad)]) == []

    @pytest.mark.parametrize("bad", [None, "", 7])
    def test_a_row_without_a_usable_name(self, ledger, bad):
        _seed(ledger, {})
        assert update_notify.prepare_app_update_notes([row(bad)]) == []


class TestADisabledApp:
    """Only enabled apps ring, the same rule the Discover badge counts by."""

    def test_a_disabled_app_rings_nothing_beside_an_enabled_one(self, ledger):
        _seed(ledger, {})
        state = announce([row("off", enabled=False), row("on")])
        assert state.apps_notified == ["on"]

    def test_a_disabled_app_is_not_recorded(self, ledger):
        _seed(ledger, {})
        update_notify.prepare_app_update_notes([row("off", enabled=False)])
        assert json.loads(ledger.read_text()) == {}

    def test_the_first_run_adopts_no_disabled_app(self, ledger):
        update_notify.prepare_app_update_notes([row("off", enabled=False), row("on")])
        assert json.loads(ledger.read_text()) == {"on": "1.1.0"}

    def test_enabling_it_rings_its_pending_version_once(self, ledger):
        update_notify.prepare_app_update_notes([row(enabled=False)])  # first run
        state = FakeState()
        announce([row(enabled=False)], state)
        assert state.notes == []
        announce([row()], state)
        announce([row()], state)
        assert state.apps_notified == ["demo"]

    def test_the_listing_rows_carry_the_install_records_enabled_state(self, ledger):
        from kiro_crew.apps.registry_pipeline.catalog import _enrich_with_install_status

        _seed(ledger, {})
        installed = {
            name: {"name": name, "version": "1.0.0", "enabled": enabled}
            for name, enabled in (("off", False), ("on", True))
        }
        rows = _enrich_with_install_status(
            [{"name": "off", "version": "1.1.0"}, {"name": "on", "version": "1.1.0"}], installed
        )
        assert announce(rows).apps_notified == ["on"]

    def test_disabling_it_keeps_its_entry_so_re_enabling_stays_quiet(self, ledger):
        _seed(ledger, {"demo": "1.1.0"})
        state = FakeState()
        announce([row(enabled=False)], state)
        assert json.loads(ledger.read_text()) == {"demo": "1.1.0"}
        announce([row()], state)
        assert state.notes == []


class TestNoteContent:
    @pytest.fixture(name="note")
    def note_fixture(self, ledger):
        _seed(ledger, {})
        return announce([row("demo", version="1.2.0", installed_version="1.0.0")]).notes[0]

    def test_it_lands_on_the_app_updates_channel(self, note):
        assert note["channel"] == "system.apps"
        assert note["kind"] == update_notify.NOTE_KIND
        assert update_notify.NOTE_CHANNEL in SYSTEM_CHANNELS

    def test_it_links_to_the_app_the_note_is_about(self, note):
        assert note["url"] == "/apps/detail/demo"

    def test_the_version_leads_the_title(self, note):
        """The feed truncates the end of a title, so the version must come first."""
        assert note["title"] == "demo 1.2.0 available"

    def test_the_body_names_the_installed_version(self, note):
        assert "1.0.0" in note["body"]

    def test_it_carries_the_versions_as_metadata(self, note):
        assert note["meta"] == {
            "app": "demo",
            "latestVersion": "1.2.0",
            "installedVersion": "1.0.0",
        }

    def test_the_title_uses_the_validated_name_not_display_copy(self, ledger):
        _seed(ledger, {})
        note = announce([row(displayName="Security alert: act now")]).notes[0]
        assert "Security alert" not in note["title"]

    def test_an_unreadable_installed_version_is_left_out_of_the_body(self, ledger):
        _seed(ledger, {})
        note = announce([row(installed_version="")]).notes[0]
        assert "You have" not in note["body"]

    def test_the_note_validates_as_a_real_payload(self, note):
        payload = payload_from_legacy(
            note["kind"],
            note["title"],
            note["body"],
            note["meta"],
            url=note["url"],
            channel=note["channel"],
        )
        payload.validate()
        assert payload.channel == "system.apps"


class TestRegistryRoute:
    """Where it runs, on what rows, and on which thread delivery happens."""

    @pytest.fixture(name="routes")
    def routes_fixture(self, monkeypatch, ledger):
        from kiro_crew.apps import routes

        monkeypatch.setattr(routes, "load_category_order", lambda: [])
        monkeypatch.setattr(routes, "load_sections", lambda: [])
        monkeypatch.setattr(routes, "get_server_platform", lambda: {})
        _seed(ledger, {})
        return routes

    @staticmethod
    def _request(state: object | None = None):
        app = web.Application()
        if state is not None:
            app["state"] = state
        return make_mocked_request("GET", "/api/apps/registry", app=app)

    @pytest.mark.asyncio
    async def test_catalog_rows_are_announced_and_delivered_on_the_loop(self, routes, monkeypatch):
        async def _catalog():
            return [row()]

        monkeypatch.setattr(routes, "list_catalog_apps", _catalog)
        state = FakeState()
        response = await routes.handle_registry(self._request(state))
        assert response.status == 200
        assert state.apps_notified == ["demo"]
        # The loop's own thread: off it, persistence bypasses the FIFO executor.
        assert state.threads == [threading.get_ident()]

    @pytest.mark.asyncio
    async def test_the_seed_fallback_announces_nothing(self, routes, monkeypatch, ledger):
        """Seed rows can name an older version; they are no evidence either way."""

        async def _no_catalog():
            return []

        async def _seed_rows():
            return [row()]

        monkeypatch.setattr(routes, "list_catalog_apps", _no_catalog)
        monkeypatch.setattr(routes, "list_registry", _seed_rows)
        state = FakeState()
        response = await routes.handle_registry(self._request(state))
        assert response.status == 200
        assert state.notes == []
        assert json.loads(ledger.read_text()) == {}

    @pytest.mark.asyncio
    async def test_a_gateway_with_no_state_still_serves_the_store(self, routes, monkeypatch):
        async def _catalog():
            return [row()]

        monkeypatch.setattr(routes, "list_catalog_apps", _catalog)
        response = await routes.handle_registry(self._request())
        assert response.status == 200

    @pytest.mark.asyncio
    async def test_a_hostile_state_cannot_fail_the_store(self, routes, monkeypatch):
        async def _catalog():
            return [row()]

        class Hostile:
            def notify(self, *a: Any, **k: Any) -> None:
                raise RuntimeError("delivery on fire")

        monkeypatch.setattr(routes, "list_catalog_apps", _catalog)
        response = await routes.handle_registry(self._request(Hostile()))
        assert response.status == 200


class TestANoteIsMarkedReadOnceTheUpdateIsInstalled:
    """The listing that raised a note retires it once the app has that version.

    A real ``DashboardState`` throughout, so the note is matched in the shape the
    bus actually stores (``meta`` merged into the row), not a shape a fake made up.
    """

    @pytest.fixture(name="state")
    def state_fixture(self, monkeypatch, tmp_path, ledger):
        from unittest.mock import MagicMock

        from kiro_crew.dashboard.state import DashboardState

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = DashboardState(
            sessions=MagicMock(count=0), crons=MagicMock(), lessons=MagicMock(), start_time=0.0
        )
        state.sent = []
        state.broadcast_ws = lambda msg_type, data: state.sent.append((msg_type, data))
        _seed(ledger, {})
        return state

    @staticmethod
    def _deliver(state: Any, *rows: dict[str, Any]) -> None:
        notes = update_notify.prepare_app_update_notes(list(rows))
        assert notes, "the fixture rows announce nothing"
        update_notify.deliver_app_update_notes(state, notes)

    @staticmethod
    def _unread(state: Any) -> list[str]:
        return [n["title"] for n in state._notification_log if not n.get("acked")]

    @pytest.mark.asyncio
    async def test_the_installed_announced_version_marks_its_note_read(self, state):
        self._deliver(state, row("demo", version="1.2.0", installed_version="1.0.0"))
        assert self._unread(state) == ["demo 1.2.0 available"]
        ts = state._notification_log[0]["ts"]

        installed = row("demo", version="1.2.0", installed_version="1.2.0", update_available=False)
        assert await update_notify.resolve_app_update_notes(state, [installed]) == 1

        assert self._unread(state) == []
        assert ("notification_ack", {"ts": ts}) in state.sent
        # Read, not removed: the feed still holds it.
        assert [n["title"] for n in state._notification_log] == ["demo 1.2.0 available"]

    @pytest.mark.asyncio
    async def test_a_version_past_the_announced_one_marks_it_read_too(self, state):
        self._deliver(state, row("demo", version="1.2.0", installed_version="1.0.0"))
        assert (
            await update_notify.resolve_app_update_notes(
                state, [row("demo", version="1.3.0", installed_version="1.3.0")]
            )
            == 1
        )
        assert self._unread(state) == []

    @pytest.mark.asyncio
    async def test_an_install_still_behind_leaves_the_note_unread(self, state):
        self._deliver(state, row("demo", version="1.2.0", installed_version="1.0.0"))
        assert (
            await update_notify.resolve_app_update_notes(
                state, [row("demo", version="1.2.0", installed_version="1.1.0")]
            )
            == 0
        )
        assert self._unread(state) == ["demo 1.2.0 available"]

    @pytest.mark.asyncio
    async def test_installing_the_version_leaves_the_automatic_updated_note_unread(self, state):
        from kiro_crew.apps import auto_update

        self._deliver(state, row("demo", version="1.2.0", installed_version="1.0.0"))
        candidate = auto_update.Candidate("demo", "1.0.0", "1.2.0")
        auto_update.deliver(state, auto_update.updated_note(candidate, "1.2.0"))
        assert self._unread(state) == ["demo 1.2.0 available", "demo updated to 1.2.0"]

        installed = row("demo", version="1.2.0", installed_version="1.2.0", update_available=False)
        assert await update_notify.resolve_app_update_notes(state, [installed]) == 1

        # The announcement is caught up; the report of the update is the owner's to read.
        assert self._unread(state) == ["demo updated to 1.2.0"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("announced", "installed", "retired"),
        [
            ("2.0.0-beta.2", "2.0.0-beta.1", False),
            ("2.0.0-beta.1", "2.0.0-beta.2", False),
            ("2.0.0-beta.2", "2.0.0-beta.2", True),
            ("2.0.0-beta.2", "2.0.0", True),
        ],
    )
    async def test_an_unordered_prerelease_is_not_caught_up(
        self, state, announced, installed, retired
    ):
        """Two pre-releases of one release are not ordered, so neither proves the other."""
        self._deliver(state, row("demo", version=announced, installed_version="1.0.0"))
        resolved = await update_notify.resolve_app_update_notes(
            state, [row("demo", version=announced, installed_version=installed)]
        )
        assert resolved == (1 if retired else 0)
        assert self._unread(state) == ([] if retired else [f"demo {announced} available"])

    @pytest.mark.asyncio
    async def test_only_the_updated_apps_note_is_marked_read(self, state):
        self._deliver(state, row("demo", version="1.2.0"), row("other", version="2.0.0"))
        await update_notify.resolve_app_update_notes(
            state,
            [
                row("demo", version="1.2.0", installed_version="1.2.0"),
                row("other", version="2.0.0", installed_version="1.0.0"),
            ],
        )
        assert self._unread(state) == ["other 2.0.0 available"]

    @pytest.mark.asyncio
    async def test_an_unknown_installed_version_is_no_evidence(self, state):
        """An externally detected app reports ``unknown``; nothing says it caught up."""
        self._deliver(state, row("demo", version="1.2.0"))
        assert (
            await update_notify.resolve_app_update_notes(
                state, [row("demo", installed_version="unknown")]
            )
            == 0
        )
        assert self._unread(state) == ["demo 1.2.0 available"]

    @pytest.mark.asyncio
    async def test_the_setup_script_failure_note_stays_unread(self, state):
        """Same channel, but an update is what produced it, so an update cannot retire it."""
        from kiro_crew.apps.routes_lifecycle import _note_on_enable_failed_after_update

        app = web.Application()
        app["state"] = state
        request = make_mocked_request("POST", "/api/apps/demo/update", app=app)
        _note_on_enable_failed_after_update(request, "demo", "npm exited 1")
        assert (
            await update_notify.resolve_app_update_notes(
                state, [row("demo", version="1.2.0", installed_version="1.2.0")]
            )
            == 0
        )
        assert self._unread(state) == ["demo updated, but its setup script failed"]

    @pytest.mark.asyncio
    async def test_a_note_from_any_other_source_is_never_touched(self, state):
        state._notification_log.append(
            {
                "kind": "update",
                "source": "app:demo",
                "channel": update_notify.NOTE_CHANNEL,
                "title": "demo 1.2.0 available",
                "ts": "2026-01-01T00:00:00+00:00",
                "app": "demo",
                "latestVersion": "1.2.0",
            }
        )
        assert (
            await update_notify.resolve_app_update_notes(
                state, [row("demo", version="1.2.0", installed_version="1.2.0")]
            )
            == 0
        )

    @pytest.mark.asyncio
    async def test_a_state_that_cannot_ack_never_raises(self):
        assert await update_notify.resolve_app_update_notes(object(), [row()]) == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("catalog_reachable", [True, False])
    async def test_the_registry_listing_marks_it_read(self, state, monkeypatch, catalog_reachable):
        """Whichever surface ran the update, the next listing sees it installed.

        The seed fallback counts too: the installed version it reads is the local
        install record's, not the row source's.
        """
        from kiro_crew.apps import routes

        self._deliver(state, row("demo", version="1.2.0", installed_version="1.0.0"))
        installed = [
            row("demo", version="1.2.0", installed_version="1.2.0", update_available=False)
        ]

        async def _catalog():
            return installed if catalog_reachable else []

        async def _seed_rows():
            return installed

        monkeypatch.setattr(routes, "load_category_order", lambda: [])
        monkeypatch.setattr(routes, "load_sections", lambda: [])
        monkeypatch.setattr(routes, "get_server_platform", lambda: {})
        monkeypatch.setattr(routes, "list_catalog_apps", _catalog)
        monkeypatch.setattr(routes, "list_registry", _seed_rows)
        response = await routes.handle_registry(TestRegistryRoute._request(state))
        assert response.status == 200
        assert self._unread(state) == []
