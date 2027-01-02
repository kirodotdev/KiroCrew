"""The next start settles the overnight record: the night's result, and a line when it landed.

Covers :func:`kiro_crew.update_overnight.note_boot` and the ``overnight_update_last``
field :func:`kiro_crew.update_overnight.status_fields` serves from that record.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from kiro_crew import update_overnight

#: 01:00 UTC on the night's date, so no clock read lands before the epoch.
NOW = datetime(2026, 12, 19, 1, tzinfo=timezone.utc).timestamp()


@pytest.fixture
def record(tmp_path, monkeypatch):
    path = tmp_path / "overnight_update.json"
    monkeypatch.setattr(update_overnight, "_record_path", lambda: path)
    monkeypatch.setattr(update_overnight, "_wall", lambda: NOW)
    monkeypatch.setattr(update_overnight, "overnight_zone", lambda: ("UTC", timezone.utc))
    monkeypatch.setattr(update_overnight, "applies", lambda: True)
    path.write_text(json.dumps({"night": "2026-12-19", "from": "1.0", "to": "2.0", "at": 1.0}))
    return path


def _lines(caplog) -> list[tuple[str, str]]:
    return [
        (r.levelname, r.getMessage())
        for r in caplog.records
        if r.name == update_overnight.logger.name
    ]


def test_a_night_that_landed_is_logged_and_its_result_served(record, caplog):
    assert update_overnight.status_fields().get("overnight_update_last") is None
    with caplog.at_level("INFO", logger=update_overnight.logger.name):
        assert update_overnight.note_boot("2.0") == ""
        assert update_overnight.note_boot("2.0") == ""
    assert _lines(caplog) == [("INFO", "Overnight update: now on 2.0 (from 1.0, night 2026-12-19)")]
    settled = json.loads(record.read_text())
    assert settled.get("result") == "installed" and settled.get("settled_at") == NOW
    assert update_overnight.status_fields().get("overnight_update_last") == "installed"


def test_a_night_that_came_back_on_the_old_version_is_served_as_not_installed(record, caplog):
    with caplog.at_level("INFO", logger=update_overnight.logger.name):
        assert update_overnight.note_boot("1.0") == "2.0"
    assert _lines(caplog) == []
    settled = json.loads(record.read_text())
    assert settled["failed"] == ["2.0"] and settled.get("result") == "not_installed"
    assert update_overnight.status_fields().get("overnight_update_last") == "not_installed"
