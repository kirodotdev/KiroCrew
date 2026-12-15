"""The app auto-update ledger survives a read that ``record`` cannot make.

``record`` rewrites the whole ``auto-app-updates.json``, so it must never take a
refused read for an empty ledger: on Windows a scanner or an indexer holding the
file for that read would otherwise erase every other app's settled outcome, and
the next gateway start would retry each of those versions and post its note again.
"""

from __future__ import annotations

import errno
import json
import logging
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
