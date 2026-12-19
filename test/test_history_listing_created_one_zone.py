"""A catalog row's ``created`` names its instant in UTC, so rows sort by its text.

A dashboard chat's slot clock writes ``created_at`` in UTC and
``ConversationLog.append`` writes ``metadata_now_iso()``, the host's local time
with its offset. The stamps below carry their own offsets, as both writers make
them on a host in America/Los_Angeles, so the test reads the same in any zone.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from kiro_crew.history import ConversationLog

# 10:00 PST, as a dashboard chat's slot clock writes it (UTC).
DASHBOARD_FIRST = "2026-12-05T18:00:00.250000+00:00"
# 11:00 PST, an hour later, as ``metadata_now_iso`` writes it on that host.
CHANNEL_SECOND = "2026-12-05T11:00:00.500000-08:00"
# 12:00 PST: a transcript with no metadata line, last written then.
LEGACY_MTIME = datetime(2026, 12, 5, 20, 0, 0, tzinfo=timezone.utc).timestamp()


def _write(path: Path, *rows: dict) -> None:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def _seed(tmp_path: Path) -> ConversationLog:
    _write(
        tmp_path / "dashboard_chat-1-1.jsonl",
        {"_type": "metadata", "created_at": DASHBOARD_FIRST, "title": "Dashboard chat"},
        {"role": "user", "content": "hello"},
    )
    _write(
        tmp_path / "telegram_dm_42.jsonl",
        {"_type": "metadata", "created_at": CHANNEL_SECOND, "title": "Telegram DM"},
        {"role": "user", "content": "hi"},
    )
    legacy = tmp_path / "legacy.jsonl"
    _write(legacy, {"role": "user", "content": "from before metadata lines"})
    os.utime(legacy, (LEGACY_MTIME, LEGACY_MTIME))
    return ConversationLog(tmp_path)


def _instant(stamp: str) -> datetime:
    parsed = datetime.fromisoformat(stamp)
    assert parsed.tzinfo is not None, f"created {stamp!r} names no zone"
    return parsed


def test_created_text_order_is_creation_order(tmp_path: Path) -> None:
    # The dashboard chat was made at 10:00 PST, the Telegram DM at 11:00 PST.
    rows = [r for r in _seed(tmp_path).list_sessions() if r["key"] != "legacy"]
    by_text = [r["key"] for r in sorted(rows, key=lambda r: r["created"], reverse=True)]
    assert by_text == ["telegram_dm_42", "dashboard_chat-1-1"], {
        r["key"]: r["created"] for r in rows
    }


def test_untitled_legacy_row_sorts_by_its_instant(tmp_path: Path) -> None:
    # The transcript with no metadata line was last written at 12:00 PST.
    rows = _seed(tmp_path).list_sessions()
    by_text = [r["key"] for r in sorted(rows, key=lambda r: r["created"], reverse=True)]
    assert by_text == ["legacy", "telegram_dm_42", "dashboard_chat-1-1"], {
        r["key"]: r["created"] for r in rows
    }


def test_created_keeps_each_rows_instant(tmp_path: Path) -> None:
    rows = {r["key"]: r for r in _seed(tmp_path).list_sessions()}
    assert _instant(rows["dashboard_chat-1-1"]["created"]) == _instant(DASHBOARD_FIRST)
    assert _instant(rows["telegram_dm_42"]["created"]) == _instant(CHANNEL_SECOND)
    assert _instant(rows["legacy"]["created"]).timestamp() == LEGACY_MTIME


def test_stamp_without_an_offset_reads_as_host_local(tmp_path: Path, local_tz) -> None:
    # A naive stamp from an older build is read in the host's zone, as
    # ``transcript_sort_key`` reads one; a value that does not parse is listed
    # as stored.
    local_tz("Asia/Tokyo")
    _write(tmp_path / "naive.jsonl", {"_type": "metadata", "created_at": "2026-01-01T00:00:00"})
    _write(tmp_path / "junk.jsonl", {"_type": "metadata", "created_at": "yesterday"})
    rows = {r["key"]: r["created"] for r in ConversationLog(tmp_path).list_sessions()}
    assert rows == {"naive": "2025-12-31T15:00:00+00:00", "junk": "yesterday"}
