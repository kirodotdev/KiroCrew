"""The listing index's runtime-fabric seams: main's key maps and warning off.

Off, each pass rebuilds both key maps whole, in the pass's name order, and the index
warns once in its life. On, a pass moves only the names that came or went, and the
index warns each time it goes off.
"""

from __future__ import annotations

import json
import os

import pytest

from kiro_crew import history_listing_index, history_listing_memo
from kiro_crew.history import ConversationLog
from kiro_crew.history_listing_index import SessionListingIndex

_META = {"_type": "metadata", "created_at": "2026-01-01T00:00:00"}
_BASE_NS = 1_700_000_000 * 10**9


@pytest.fixture(autouse=True)
def _no_listing_memo(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(history_listing_memo, "TTL_SECS", 0.0)


def _write(path, n: int) -> None:
    path.write_text(json.dumps({**_META, "title": path.stem}) + "\n", encoding="utf-8")
    os.utime(path, ns=(_BASE_NS + n * 10**9, _BASE_NS + n * 10**9))


def _indexed(tmp_path) -> tuple[ConversationLog, SessionListingIndex]:
    d = tmp_path / "s"
    d.mkdir()
    for i in range(6):
        _write(d / f"dashboard_chat-{i}-{i}.jsonl", i)
    log = ConversationLog(base_dir=d)
    log._listing_index = SessionListingIndex(log, clock=lambda: 1000.0, submit=lambda job: None)
    assert log.list_sessions_indexed()
    return log, log._listing_index


@pytest.mark.parametrize("fabric", ["0", "1"], ids=["off", "on"])
def test_a_pass_keys_every_stem_and_off_rebuilds_the_maps(tmp_path, monkeypatch, fabric) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    log, index = _indexed(tmp_path)
    safe_of, by_safe = index._safe_of, index._by_safe
    _write(log._dir / "dashboard_chat-9-9.jsonl", 9)
    os.remove(log._dir / "dashboard_chat-2-2.jsonl")
    index._reset(
        {s: e for s, e in index._entries.items() if s != "dashboard_chat-2-2"},
        [s for s in index._order if s != "dashboard_chat-2-2"] + ["dashboard_chat-9-9"],
    )
    assert set(index._safe_of) == set(index._order)
    assert sorted(s for stems in index._by_safe.values() for s in stems) == sorted(index._order)
    # Main builds both maps afresh on each pass; the fabric edits them in place.
    kept = index._safe_of is safe_of and index._by_safe is by_safe
    assert kept is (fabric == "1")


@pytest.mark.parametrize("fabric", ["0", "1"], ids=["off", "on"])
def test_off_the_index_warns_once_in_its_life(tmp_path, monkeypatch, fabric) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    _, index = _indexed(tmp_path)
    warnings: list[str] = []
    monkeypatch.setattr(
        history_listing_index.logger, "warning", lambda msg, *args: warnings.append(msg % args)
    )
    for _ in range(2):
        index._stop("over")
        index._over = False  # as a build that fit again leaves it
    assert len([w for w in warnings if "Session listing index off" in w]) == (
        2 if fabric == "1" else 1
    )
