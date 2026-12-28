"""Daily memory history names its day and stamp in the ``[CURRENT DATE]`` zone.

The test instant is 02:30 UTC, which is 21:30 EST the evening before in New York.
"""

from __future__ import annotations

from unittest.mock import patch

import kiro_crew.memory as memory_module
from kiro_crew import host_timezone, memory_stores, vector_memory
from kiro_crew.memory import MemoryStore
from kiro_crew.testing.clock import ManualClock
from kiro_crew.vector_memory import create_member_database, open_member_database

_INSTANT = 1_797_647_400.0  # 02:30 UTC


def _day_file(tmp_path, day: str) -> str:
    return (tmp_path / "memory" / "history" / f"{day}.md").read_text(encoding="utf-8")


def test_a_v1_entry_goes_into_the_configured_zones_day(tmp_path, monkeypatch, local_tz) -> None:
    local_tz("UTC")  # a process zone that differs from the setting's
    ManualClock(start=_INSTANT).install(monkeypatch, memory_module, time=False, datetime=True)
    store = MemoryStore(workspace=tmp_path)
    with patch("kiro_crew.cron.published_config_timezone", return_value="America/New_York"):
        store.append_history("evening entry")
    assert "#### 21:30 EST\nevening entry" in _day_file(tmp_path, "2026-12-18")


def test_a_v1_entry_follows_a_host_zone_change(tmp_path, monkeypatch) -> None:
    """No setting: the host zone as last detected, not the zone the process started in."""
    ManualClock(start=_INSTANT).install(monkeypatch, memory_module, time=False, datetime=True)
    store = MemoryStore(workspace=tmp_path)
    with patch("kiro_crew.cron.published_config_timezone", return_value=""):
        host_timezone.publish_host_timezone("America/New_York")
        store.append_history("in New York")
        host_timezone.publish_host_timezone("Asia/Tokyo")
        store.append_history("in Tokyo")
    assert "#### 21:30 EST\nin New York" in _day_file(tmp_path, "2026-12-18")
    assert "#### 11:30 JST\nin Tokyo" in _day_file(tmp_path, "2026-12-19")


def test_a_member_entry_goes_into_the_configured_zones_day(tmp_path, monkeypatch, local_tz) -> None:
    local_tz("UTC")  # a process zone that differs from the setting's
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: tmp_path / "memory_stores")
    path = tmp_path / "memory_stores" / "alice-store" / "memory.db"
    create_member_database(path, member_id="alice-id", store_id="alice-store")
    tier = open_member_database(path, member_id="alice-id", store_id="alice-store")
    try:
        ManualClock(start=_INSTANT).install(monkeypatch, vector_memory, time=False, datetime=True)
        with patch("kiro_crew.cron.published_config_timezone", return_value="America/New_York"):
            tier.append_history("evening entry")
            editable = tier.read_editable_history()
        row = tier.db.execute(
            "SELECT content FROM memory_history WHERE day=?", ("2026-12-18",)
        ).fetchone()
    finally:
        tier.close()
    assert row is not None and "#### 21:30 EST\nevening entry" in row[0]
    assert editable == row[0]
