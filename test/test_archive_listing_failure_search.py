"""An archive folder that cannot be listed must not read as "this chat never rotated".

``rotated_segment_paths`` promises an ``OSError`` when ``sessions/archive/`` cannot
be listed, and every caller is written for it: search reads it as "could not read"
and caches nothing, the slot-detail page answers a retryable 503, the dedupe append
refuses. The listing goes through ``Path.glob``, which swallows the ``OSError`` of
its ``scandir`` and yields nothing. One index pass that meets a failed listing
(``EMFILE`` on a busy gateway, a share or sync folder that drops for a moment) then
stores the chat's text WITHOUT its rotated head, vouched for by the live file's stat,
and search never finds a word only the rotated rows hold until the chat is written
again. The failure is injected by replacing ``os.scandir`` and ``os.listdir`` for the
archive folder only, so the test runs the same on Windows.
"""

from __future__ import annotations

import errno
import os

import pytest

from kiro_crew import history_archive_text, history_search
from kiro_crew._sqlite_compat import fts5_available
from kiro_crew.history import ConversationLog
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


@pytest.fixture(autouse=True)
def _small_rotation(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 400)
    _floor_monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 3)
    _floor_monkeypatch.setattr(history_search, "_INDEX_QUIET_WINDOW_SECS", 0.0)


def _rotated_log(base):
    log = ConversationLog(base_dir=base)
    log.append("alpha", "user", "tamarind is the word only the first message holds")
    for i in range(20):
        log.append("alpha", "user", f"filler message number {i:02d} with enough text to rotate")
    assert list((base / "archive").glob("alpha__*.jsonl")), "fixture must rotate"
    assert all("tamarind" not in m.get("content", "") for m in log.read_messages("alpha"))
    return log


def _fail_listing(monkeypatch: pytest.MonkeyPatch, folder) -> dict[str, bool]:
    """Make listing *folder* raise EMFILE while the returned switch is on."""
    state = {"on": True}
    real_scandir, real_listdir = os.scandir, os.listdir

    def _check(path) -> None:
        if isinstance(path, int):  # a directory descriptor (``os.fwalk``)
            return
        if state["on"] and os.path.normcase(os.fspath(path)) == os.path.normcase(os.fspath(folder)):
            raise OSError(errno.EMFILE, "Too many open files", os.fspath(path))

    def scandir(path="."):
        _check(path)
        return real_scandir(path)

    def listdir(path="."):
        _check(path)
        return real_listdir(path)

    monkeypatch.setattr(os, "scandir", scandir)
    monkeypatch.setattr(os, "listdir", listdir)
    return state


def test_an_unlistable_archive_raises_rather_than_answering_no_segments(tmp_path, monkeypatch):
    _rotated_log(tmp_path)
    _fail_listing(monkeypatch, tmp_path / "archive")

    with pytest.raises(OSError):
        history_archive_text.rotated_segment_paths(tmp_path, "alpha")
    with pytest.raises(OSError):
        list(history_archive_text.iter_rotated_texts(tmp_path, "alpha"))


@pytest.mark.skipif(not fts5_available(), reason="SQLite built without FTS5")
def test_an_index_pass_during_a_failed_listing_does_not_lose_the_rotated_words(
    tmp_path, monkeypatch
):
    log = _rotated_log(tmp_path)
    switch = _fail_listing(monkeypatch, tmp_path / "archive")

    # One index pass while the archive folder cannot be listed.
    log._catalog_projection.backfill_index(budget_secs=FALLBACK_TIMEOUT_SECS)

    # The folder lists again; the next pass and a fresh process both search.
    switch["on"] = False
    log._catalog_projection.backfill_index(budget_secs=FALLBACK_TIMEOUT_SECS)
    fresh = ConversationLog(base_dir=tmp_path)

    assert [row["key"] for row in fresh.search_sessions("tamarind", 10)] == ["alpha"]


def test_the_mid_rotation_probe_raises_when_the_archive_cannot_be_listed(tmp_path, monkeypatch):
    log = ConversationLog(base_dir=tmp_path)
    log.append("dashboard:chat-1-100", "user", "head row", tab_id="tab-mid")
    log.append("dashboard:chat-2-200", "user", "tail row", tab_id="tab-mid")
    (tmp_path / "archive").mkdir()
    assert log.chain_mid_rotation("dashboard:chat-2-200") is False

    _fail_listing(monkeypatch, tmp_path / "archive")

    with pytest.raises(OSError, match="mid-rotation probe"):
        log.chain_mid_rotation("dashboard:chat-2-200")
