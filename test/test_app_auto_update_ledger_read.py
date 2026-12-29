"""The app auto-update ledger survives a read that ``record`` cannot make.

``record`` rewrites the whole ``auto-app-updates.json``, so it must never take a
refused read for an empty ledger: on Windows a scanner or an indexer holding the
file for that read would otherwise erase every other app's settled outcome, and
the next gateway start would retry each of those versions and post its note again.
A failed update's count read is retried the same way, so a short hold neither
restarts the count nor posts the failed note again, and a longer one never lowers
the count and repeats the note at most once per run. A check's read of which
versions are settled is retried too, and a check that still cannot read the file
updates no app instead of trying every settled version again.
"""

from __future__ import annotations

import errno
import json
import logging
import types
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import pytest
from windows_sim import (
    atomic_write_retries_as_on_windows,
    read_sharing_violation,
    read_text_sharing_violation,
    replace_sharing_violation,
)

from kiro_crew.apps import auto_update
from kiro_crew.config.integration_sections import AppUpdatesConfig

_B = auto_update.Candidate("app-b", "1.0.0", "2.0.0")
_C = auto_update.Candidate("app-c", "1.0.0", "1.4.0")
_OTHERS = {
    "app-b": {"version": "2.0.0", "outcome": "failed", "attempts": "3"},
    "app-c": {"version": "1.4.0", "outcome": "needs_consent"},
}
_A = {"app-a": {"version": "1.1.0", "outcome": "updated"}}


@pytest.fixture()
def ledger_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    return home


@pytest.fixture()
def ledger(ledger_home):
    """A ledger holding two other apps' settled outcomes, with Windows's retries on."""
    path = auto_update._ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(_OTHERS), encoding="utf-8")
    with atomic_write_retries_as_on_windows():
        yield path


@contextmanager
def _ledger_held(times: int):
    """Another program holds the ledger: its first *times* reads are refused.

    Both reads fault: ``record`` reads bytes, and the display read (and the base's
    ``record``) reads text.
    """
    name = auto_update.LEDGER_FILENAME
    with (
        read_sharing_violation(match=name, times=times),
        read_text_sharing_violation(match=name, times=times),
    ):
        yield


def _record_a() -> None:
    auto_update.record("app-a", "1.1.0", auto_update.OUTCOME_UPDATED)


def _on_disk(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _others_still_settled() -> bool:
    auto_update.reset_for_boot()  # the next gateway start reads the file alone
    ledger = auto_update.read_ledger()
    return auto_update.already_settled(ledger, _B) and auto_update.already_settled(ledger, _C)


class TestLedgerReadFailure:
    def test_a_hold_past_the_retry_leaves_the_file_and_says_so(self, ledger, caplog):
        caplog.set_level(logging.WARNING, logger=auto_update.__name__)
        with _ledger_held(times=10_000):
            _record_a()
            # The display read stays lenient: an unreadable file reads as this run's records.
            assert auto_update.read_ledger() == _A
        assert _on_disk(ledger) == _OTHERS
        assert [
            r
            for r in caplog.records
            if r.name == auto_update.__name__ and "left it as it is" in r.getMessage()
        ]
        assert _others_still_settled()

    def test_a_short_hold_is_waited_out_and_every_entry_is_kept(self, ledger):
        with _ledger_held(times=2):
            _record_a()
        assert _on_disk(ledger) == {**_OTHERS, **_A}
        assert _others_still_settled()

    def test_a_read_error_that_is_not_a_hold_leaves_the_file(self, ledger):
        def _failing(read):
            def _read(path, *args, **kwargs):
                if path.name == auto_update.LEDGER_FILENAME:
                    raise OSError(errno.EIO, "Input/output error", str(path))
                return read(path, *args, **kwargs)

            return _read

        with (
            patch.object(Path, "read_text", _failing(Path.read_text)),
            patch.object(Path, "read_bytes", _failing(Path.read_bytes)),
        ):
            _record_a()
        assert _on_disk(ledger) == _OTHERS

    def test_an_outcome_kept_in_memory_reaches_the_file_with_the_next_record(self, ledger):
        with _ledger_held(times=10_000):
            _record_a()
        auto_update.record("app-d", "3.0.0", auto_update.OUTCOME_NO_CHANGE)
        assert _on_disk(ledger) == {
            **_OTHERS,
            **_A,
            "app-d": {"version": "3.0.0", "outcome": "no_change"},
        }

    def test_a_hold_on_the_write_as_well_leaves_the_file(self, ledger):
        # The read is waited out, so the write runs and is refused past its own retry.
        name = auto_update.LEDGER_FILENAME
        with _ledger_held(times=2), replace_sharing_violation(match=name, times=10_000) as write:
            _record_a()
        assert write["n"] > 1
        assert _on_disk(ledger) == _OTHERS
        assert auto_update.read_ledger() == {**_OTHERS, **_A}
        assert _others_still_settled()

    def test_a_missing_ledger_is_created(self, ledger_home):
        _record_a()
        assert _on_disk(auto_update._ledger_path()) == _A

    @pytest.mark.parametrize("raw", [b"{not json", b"[]", b"\xff"])
    def test_a_malformed_ledger_is_replaced_as_before(self, ledger, raw):
        ledger.write_bytes(raw)
        _record_a()
        assert _on_disk(ledger) == _A


_X = auto_update.Candidate("app-x", "1.0.0", "1.1.0")
_X_TWICE = {"app-x": {"version": "1.1.0", "outcome": "failed", "attempts": "2"}}
_X_NOTE = "app-x 1.1.0 could not be installed"


class _Bell:
    """The ``state`` ``update_one`` needs: no sessions, no crons, and the notes it posts."""

    crons = None

    def __init__(self) -> None:
        self.titles: list[str] = []

    def notify(self, kind, title, body, **kwargs) -> None:  # type: ignore[no-untyped-def]
        self.titles.append(title)


@pytest.fixture()
def failing_update(monkeypatch):
    """The Update sequence fails every time, as a build error that recurs does."""
    import kiro_crew.apps.routes as routes_mod

    async def _apply(name, **kwargs):  # type: ignore[no-untyped-def]
        return 400, {"ok": False, "error": "build failed"}

    monkeypatch.setattr(routes_mod, "apply_app_update", _apply)


@pytest.fixture()
def failed_twice(ledger, failing_update):
    """app-x 1.1.0 failed twice in an earlier run, beside two other apps' outcomes."""
    ledger.write_text(json.dumps({**_OTHERS, **_X_TWICE}), encoding="utf-8")
    return ledger


async def _fail_x(bell: _Bell) -> None:
    assert await auto_update.update_one(bell, _X) == auto_update.OUTCOME_FAILED


class TestTheFailedCountRead:
    """The failure branch's count and note come from the file once a retry reads it."""

    @pytest.mark.asyncio
    async def test_a_hold_on_the_first_read_is_waited_out(self, failed_twice):
        bell = _Bell()
        with _ledger_held(times=1):
            await _fail_x(bell)
        assert _on_disk(failed_twice)["app-x"]["attempts"] == "3"
        assert bell.titles == []
        auto_update.reset_for_boot()
        assert auto_update.already_settled(auto_update.read_ledger(), _X)

    @pytest.mark.asyncio
    async def test_a_hold_past_the_retry_keeps_the_count_and_says_so(self, failed_twice, caplog):
        caplog.set_level(logging.WARNING, logger=auto_update.__name__)
        bell = _Bell()
        with _ledger_held(times=10_000):
            await _fail_x(bell)
        assert _on_disk(failed_twice) == {**_OTHERS, **_X_TWICE}
        # This run's count of 1 reaches the file with the next record, and never lowers 2.
        _record_a()
        assert _on_disk(failed_twice)["app-x"] == _X_TWICE["app-x"]
        # This run had not noted app-x, so its note repeats once, as on main.
        assert bell.titles == [_X_NOTE]
        named = [
            r
            for r in caplog.records
            if r.name == auto_update.__name__ and auto_update.LEDGER_FILENAME in r.getMessage()
        ]
        assert len(named) == 1

    @pytest.mark.asyncio
    async def test_a_refused_read_after_this_run_noted_the_version_posts_none_and_ends_at_three(
        self, ledger, failing_update
    ):
        bell = _Bell()
        seen: list[tuple[str, str]] = []

        def _counts() -> None:
            mine = auto_update.read_ledger()["app-x"]["attempts"]
            seen.append((mine, _on_disk(ledger)["app-x"]["attempts"]))

        await _fail_x(bell)
        _counts()
        with _ledger_held(times=10_000):
            await _fail_x(bell)
        _counts()
        assert bell.titles == [_X_NOTE]
        await _fail_x(bell)
        _counts()
        assert seen == [("1", "1"), ("2", "1"), ("3", "3")]
        auto_update.reset_for_boot()
        assert auto_update.already_settled(auto_update.read_ledger(), _X)
        assert bell.titles == [_X_NOTE]

    @pytest.mark.asyncio
    async def test_a_later_readable_file_keeps_the_higher_count(self, failed_twice):
        # The held try counts 1 for this run and the file's 2 wins over it, so that try is
        # not added to the file's count and app-x is not settled: its fourth try in all
        # records 3 and settles.
        bell = _Bell()
        with _ledger_held(times=10_000):
            await _fail_x(bell)
        assert not auto_update.already_settled(auto_update.read_ledger(), _X)
        await _fail_x(bell)
        assert _on_disk(failed_twice)["app-x"]["attempts"] == "3"
        auto_update.reset_for_boot()
        assert auto_update.already_settled(auto_update.read_ledger(), _X)
        assert bell.titles == [_X_NOTE]

    @pytest.mark.asyncio
    async def test_a_count_read_that_keeps_failing_posts_one_note_and_settles_at_three(
        self, ledger, failing_update
    ):
        # Each try stops and restarts the app, so this run's own count still ends them,
        # and its own record of the first note keeps the next two from repeating it.
        bell = _Bell()
        with _ledger_held(times=10_000):
            for _ in range(auto_update.MAX_FAILED_ATTEMPTS):
                assert not auto_update.already_settled(auto_update.read_ledger(), _X)
                await _fail_x(bell)
            mine = auto_update.read_ledger()
        assert auto_update.already_settled(mine, _X)
        assert mine["app-x"]["attempts"] == "3"
        assert bell.titles == [_X_NOTE]
        assert _on_disk(ledger) == _OTHERS

    @pytest.mark.asyncio
    async def test_a_missing_ledger_counts_the_first_failure(self, ledger_home, failing_update):
        bell = _Bell()
        with atomic_write_retries_as_on_windows():
            await _fail_x(bell)
        assert bell.titles == [_X_NOTE]
        assert _on_disk(auto_update._ledger_path())["app-x"]["attempts"] == "1"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("raw", [b"{not json", b"\xff"])
    async def test_a_corrupt_ledger_counts_from_empty(self, ledger, failing_update, raw):
        ledger.write_bytes(raw)
        bell = _Bell()
        await _fail_x(bell)
        assert bell.titles == [_X_NOTE]
        assert _on_disk(ledger) == {"app-x": {**_X_TWICE["app-x"], "attempts": "1"}}


@pytest.fixture()
def due(monkeypatch):
    """A check that finds app-b, app-c and app-x pending; returns the apps it updated."""
    updated: list[str] = []

    async def _refresh() -> None:
        return None

    async def _update_one(state, candidate):  # type: ignore[no-untyped-def]
        updated.append(candidate.name)
        return auto_update.OUTCOME_UPDATED

    monkeypatch.setattr(auto_update, "refresh_published", _refresh)
    monkeypatch.setattr(auto_update, "find_candidates", lambda config: [_B, _C, _X])
    monkeypatch.setattr(auto_update, "update_one", _update_one)
    return updated


async def _check() -> dict[str, str]:
    config = types.SimpleNamespace(app_updates=AppUpdatesConfig(mode="on"), apps={})
    return await auto_update.run_check(_Bell(), config)


class TestTheSettleRead:
    """``run_check`` decides which versions are tried from the file, never from a refused read."""

    @pytest.mark.asyncio
    async def test_a_short_hold_is_waited_out_and_settled_versions_stay_settled(self, ledger, due):
        with _ledger_held(times=2):
            assert await _check() == {"app-x": auto_update.OUTCOME_UPDATED}
        assert due == ["app-x"]

    @pytest.mark.asyncio
    async def test_a_hold_past_the_retry_updates_no_app_and_says_so(self, ledger, due, caplog):
        caplog.set_level(logging.WARNING, logger=auto_update.__name__)
        with _ledger_held(times=10_000):
            assert await _check() == {}
        assert due == []
        named = [
            r
            for r in caplog.records
            if r.name == auto_update.__name__ and auto_update.LEDGER_FILENAME in r.getMessage()
        ]
        assert len(named) == 1
        assert _on_disk(ledger) == _OTHERS
        # The next check reads the file again and tries only the version not settled.
        assert await _check() == {"app-x": auto_update.OUTCOME_UPDATED}
        assert due == ["app-x"]

    @pytest.mark.asyncio
    async def test_a_read_error_that_is_not_a_hold_updates_no_app(self, ledger, due):
        def _failing(read):  # type: ignore[no-untyped-def]
            def _read(path, *args, **kwargs):  # type: ignore[no-untyped-def]
                if path.name == auto_update.LEDGER_FILENAME:
                    raise OSError(errno.EIO, "Input/output error", str(path))
                return read(path, *args, **kwargs)

            return _read

        with (
            patch.object(Path, "read_text", _failing(Path.read_text)),
            patch.object(Path, "read_bytes", _failing(Path.read_bytes)),
        ):
            assert await _check() == {}
        assert due == []

    @pytest.mark.asyncio
    async def test_a_missing_ledger_tries_every_pending_version(self, ledger_home, due):
        with atomic_write_retries_as_on_windows():
            await _check()
        assert due == ["app-b", "app-c", "app-x"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("raw", [b"{not json", b"[]", b"\xff"])
    async def test_a_malformed_ledger_tries_every_pending_version_as_before(self, ledger, due, raw):
        ledger.write_bytes(raw)
        await _check()
        assert due == ["app-b", "app-c", "app-x"]

    @pytest.mark.asyncio
    async def test_a_version_this_run_settled_stays_settled_over_the_file(self, ledger, due):
        auto_update.record("app-x", "1.1.0", auto_update.OUTCOME_NO_CHANGE)
        assert await _check() == {}
        assert due == []
