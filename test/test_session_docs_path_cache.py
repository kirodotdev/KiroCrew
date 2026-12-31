"""The session-docs file-change cache holds changed paths only, for every session.

``GET /api/artifacts/session-docs`` walks every session through
``ConversationLog.read_file_change_messages``. A cache smaller than the store
is evicted before reuse by that walk, and a cache that keeps ``before``/``after``
bodies is too large to cover the store. The display scan checks each cached entry
against the listing index's identity for its file, so an unchanged session costs
no ``stat``.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from kiro_crew import history_projection
from kiro_crew.dashboard.handlers import artifacts as h
from kiro_crew.history import ConversationLog
from kiro_crew.history_cache import _TRANSCRIPT_CACHE_MAX
from kiro_crew.history_listing_index import SessionListingIndex

#: More sessions than the general transcript cache bound.
_SESSIONS = _TRANSCRIPT_CACHE_MAX + 44


def _write(path: Path, rows: list[object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8", newline="\n")


def _rows(i: int, doc: str) -> list[object]:
    return [
        {"_type": "metadata", "title": f"s{i}"},
        {"role": "user", "content": "write it", "ts": f"2026-11-03T00:00:{i % 60:02d}"},
        {
            "role": "assistant",
            "content": "done",
            "ts": f"2026-11-03T00:01:{i % 60:02d}",
            "meta": {
                "file_changes": [
                    {"path": doc, "before": "a" * 4096, "after": "b" * 4096, "kind": "edit"},
                    {"path": f"/tmp/code_{i}.py", "before": "", "after": "x = 1\n"},
                    "not-a-dict",
                    {"path": 123},
                    {"before": "no path"},
                ]
            },
        },
        {
            "role": "assistant",
            "content": "nothing usable",
            "ts": "2026-11-03T00:02:00",
            "meta": {"file_changes": ["bad", {"path": None}]},
        },
    ]


@pytest.fixture
def store(tmp_path: Path) -> ConversationLog:
    log = ConversationLog(base_dir=tmp_path)
    for i in range(_SESSIONS):
        _write(log._path(f"sess{i}"), _rows(i, f"/tmp/docs/report_{i}.md"))
    return log


class _FullTranscriptLog:
    """The same store read through full transcripts: every change kept whole."""

    def __init__(self, log: ConversationLog):
        self._log = log

    def list_sessions(self):
        return self._log.list_sessions()

    list_sessions_indexed = list_sessions

    def read_messages(self, key):
        return self._log.read_messages(key)


def _count_file_reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    opened: list[str] = []
    real = history_projection.bounded_raw_records

    def counting(handle, path, *args, **kwargs):
        opened.append(str(path))
        return real(handle, path, *args, **kwargs)

    monkeypatch.setattr(history_projection, "bounded_raw_records", counting)
    return opened


def test_output_matches_full_transcript_scan_and_cache_holds_paths_only(store):
    sessions = store.list_sessions()
    assert len(sessions) == _SESSIONS

    projected = h._collect_session_docs(store, {"/tmp/docs/report_3.md": "saved-slug"})
    reference = h._collect_session_docs(
        _FullTranscriptLog(store), {"/tmp/docs/report_3.md": "saved-slug"}
    )
    assert len(projected) == _SESSIONS
    assert json.dumps(projected, sort_keys=False) == json.dumps(reference, sort_keys=False)

    assert len(store._file_change_cache) == _SESSIONS
    for i in range(_SESSIONS):
        entry = store._file_change_cache.get(f"sess{i}")
        assert entry is not None
        assert entry.messages == [
            {
                "ts": f"2026-11-03T00:01:{i % 60:02d}",
                "role": "assistant",
                "meta": {
                    "file_changes": [
                        {"path": f"/tmp/docs/report_{i}.md"},
                        {"path": f"/tmp/code_{i}.py"},
                    ]
                },
            }
        ]


def test_second_scan_over_more_than_256_sessions_reads_no_file(store, monkeypatch):
    h._collect_session_docs(store, {})
    opened = _count_file_reads(monkeypatch)

    second = h._collect_session_docs(store, {})

    assert opened == []
    assert len(second) == _SESSIONS


def test_changed_session_file_is_read_again_and_picked_up(store, monkeypatch):
    h._collect_session_docs(store, {})
    _write(store._path("sess7"), _rows(7, "/tmp/docs/renamed.md"))
    opened = _count_file_reads(monkeypatch)

    out = h._collect_session_docs(store, {})

    assert opened == [str(store._path("sess7"))]
    paths = {e["path"] for e in out}
    assert "/tmp/docs/renamed.md" in paths
    assert "/tmp/docs/report_7.md" not in paths


def test_cache_memory_is_paths_only(store):
    h._collect_session_docs(store, {})
    entries = [store._file_change_cache.get(f"sess{i}") for i in range(_SESSIONS)]
    sizes = [sys.getsizeof(json.dumps(e.messages)) for e in entries if e is not None]
    # Two short paths and one timestamp per session; the 8 KiB of before/after
    # bodies per session are not kept.
    assert sizes and max(sizes) < 400


def _index(log: ConversationLog) -> None:
    """A listing index whose reconcile runs only when the test calls it."""
    log._listing_index = SessionListingIndex(log, clock=lambda: 0.0, submit=lambda job: None)


def _count_transcript_stats(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    stats: list[str] = []
    real = os.stat

    def counting(path, *args, **kwargs):
        if str(path).endswith(".jsonl"):
            stats.append(str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", counting)
    return stats


def test_display_scan_of_an_unchanged_store_stats_no_transcript(store, monkeypatch):
    _index(store)
    first = h._scan_session_docs(store, {})
    stats = _count_transcript_stats(monkeypatch)

    second = h._scan_session_docs(store, {})

    assert stats == []
    assert second == first
    # The counter sees the per-session stats the scan without the index makes.
    h._collect_session_docs(store, {})
    assert len(set(stats)) == _SESSIONS


def test_display_scan_reads_only_the_session_written_since(store, monkeypatch):
    _index(store)
    h._scan_session_docs(store, {})
    store.append(
        "sess7", "assistant", "done", extra_meta={"file_changes": [{"path": "/tmp/docs/new.md"}]}
    )
    opened = _count_file_reads(monkeypatch)

    out = h._scan_session_docs(store, {})

    assert opened == [str(store._path("sess7"))]
    assert "/tmp/docs/new.md" in {e["path"] for e in out}


def test_display_scan_sees_an_outside_write_after_the_reconcile(store):
    _index(store)
    h._scan_session_docs(store, {})
    _write(store._path("sess7"), _rows(7, "/tmp/docs/renamed.md"))

    store._listing_index.reconcile()
    out = h._scan_session_docs(store, {})

    paths = {e["path"] for e in out}
    assert "/tmp/docs/renamed.md" in paths
    assert "/tmp/docs/report_7.md" not in paths


def test_one_chats_documents_read_that_chats_file_only(store, monkeypatch):
    """A chat being opened asks for its own documents, before any listing was built."""
    _write(store._path("dashboard_chat-1-9"), _rows(9, "/tmp/docs/slot.md"))
    everything = {e["session_key"]: e for e in h._scan_session_docs(store, {})}
    fresh = ConversationLog(base_dir=store._dir)
    monkeypatch.setattr(fresh, "list_sessions_indexed", lambda: pytest.fail("listed every session"))
    opened = _count_file_reads(monkeypatch)

    # The slot's name and its transcript's name both reach it.
    for name in ("chat-1-9", "dashboard_chat-1-9"):
        assert h._scan_session_docs(fresh, {}, name) == [everything["dashboard_chat-1-9"]]
    assert h._scan_session_docs(fresh, {}, "sess7") == [everything["sess7"]]
    assert {Path(path).stem for path in opened} == {"dashboard_chat-1-9", "sess7"}
    # Neither a missing chat nor a spelling the listing would not match reaches a file.
    for name in ("sess", "nope", "dashboard:chat-1-9", "../sess7", "x" * 5000):
        assert h._scan_session_docs(fresh, {}, name) == []


def test_the_scan_that_authorizes_a_save_still_reads_every_chat(store, tmp_path):
    docs = [tmp_path / f"report_{i}.md" for i in (3, 200)]
    for i, doc in zip((3, 200), docs):
        doc.write_text("text", encoding="utf-8")
        _write(store._path(f"sess{i}"), _rows(i, str(doc)))
    want = {(st.st_dev, st.st_ino) for st in map(os.stat, docs)}
    assert want <= h._recorded_doc_identities(store)
