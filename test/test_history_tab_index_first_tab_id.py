"""A key's first tab id joins a built tab-id index in place, as a new file's does.

A session-control create (``session_create._persist_birth``) writes a new session's
first tab id through ``update_metadata``, which dropped the whole index whenever the
tab id changed -- and for a birth it always changes, from none. On a bench of four
conductors starting 400 workers that was 400 of 417 drops, and each drop made the
next chained read rebuild the index under the log's lock (409 ms at 4000
transcripts). The first tab id now joins its chain in place; a tab id that moves from
one value to another still drops the index.
"""

from __future__ import annotations

import random

import pytest

from kiro_crew import history as history_mod
from kiro_crew import history_projection_reads as hpr
from kiro_crew.history import ConversationLog

# The in-place index is Runtime Fabric behaviour.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _counting_rebuilds(monkeypatch) -> list[int]:
    count = [0]
    real = hpr.TranscriptReadProjection._rebuild_tab_id_index

    def counting(self):
        count[0] += 1
        return real(self)

    monkeypatch.setattr(hpr.TranscriptReadProjection, "_rebuild_tab_id_index", counting)
    return count


def _birth(log: ConversationLog, key: str, tab_id: str) -> None:
    """What ``_persist_birth`` writes: a metadata line carrying the new tab id."""
    log.update_metadata(key, {"agent": "kirocrew-worker", "title": key, "tab_id": tab_id})


def _fresh_index(tmp_path) -> dict[str, list[str]]:
    fresh = ConversationLog(tmp_path)
    with fresh._lock:
        fresh._rebuild_tab_id_index()
    return {tab: sorted(keys) for tab, keys in (fresh._tab_id_index or {}).items()}


def _kept_index(log: ConversationLog) -> dict[str, list[str]]:
    with log._lock:
        if log._tab_id_index is None:
            log._rebuild_tab_id_index()
        return {tab: sorted(keys) for tab, keys in (log._tab_id_index or {}).items()}


def test_session_control_creates_against_a_built_index_rebuild_nothing(tmp_path, monkeypatch):
    log = ConversationLog(tmp_path)
    for i in range(3):
        log.append(f"dashboard:chat-old{i}-1", "user", "hi", tab_id=f"tab-old{i}")
    assert log.read_messages_chained("dashboard:chat-old0-1")
    rebuilds = _counting_rebuilds(monkeypatch)
    for i in range(10):
        key = f"dashboard:chat-w{i}-1"
        _birth(log, key, f"tab-w{i}")
        # Each worker's first turn reads its chain, as build_session_replay does.
        assert log._read_projection.chained_keys(key) == [key]
    assert rebuilds[0] == 0


def test_after_a_mixed_sequence_the_kept_index_equals_a_rebuild(tmp_path, monkeypatch):
    monkeypatch.setattr(history_mod, "_SESSION_MAX_BYTES", 2_000)
    log = ConversationLog(tmp_path)
    log.append("dashboard:chat-a-1", "user", "a", tab_id="tab-a")
    log.append("dashboard:chat-b-1", "user", "b")  # an existing file with no tab id
    log.append("dashboard:chat-c-1", "user", "c", tab_id="tab-c")
    log.append("dashboard:chat-r-1", "user", "r", tab_id="tab-r")
    assert log.read_messages_chained("dashboard:chat-a-1")

    _birth(log, "dashboard:chat-n-1", "tab-n")  # a new file
    _birth(log, "dashboard:chat-b-1", "tab-b")  # first tab id on an existing file
    log.update_metadata("dashboard:chat-c-1", {"tab_id": "tab-c2"})  # a tab id that moves
    _birth(log, "dashboard:chat-a-2", "tab-a")  # joins an existing chain
    for i in range(40):  # past the rotation size: the transcript rotates
        log.append("dashboard:chat-r-1", "assistant", f"line {i} " + "x" * 80)
    _birth(log, "slack:1795900000.000100", "tab-s")  # a key the index never holds

    assert _kept_index(log) == _fresh_index(tmp_path)


def test_random_sequences_keep_the_index_equal_to_a_rebuild(tmp_path, monkeypatch):
    monkeypatch.setattr(history_mod, "_SESSION_MAX_BYTES", 3_000)
    rng = random.Random(20261128)
    for run in range(6):
        root = tmp_path / f"run{run}"
        root.mkdir()
        log = ConversationLog(root)
        keys = [f"dashboard:chat-k{i}-1" for i in range(6)]
        tabs = [f"tab-{i}" for i in range(4)]
        for step in range(60):
            key, tab = rng.choice(keys), rng.choice(tabs)
            action = rng.choice(("birth", "append", "append_tab", "move", "read"))
            if action == "birth":
                _birth(log, key, tab)
            elif action == "append":
                log.append(key, "user", f"s{step} " + "y" * 60)
            elif action == "append_tab":
                log.append(key, "user", f"s{step}", tab_id=tab)
            elif action == "move":
                log.update_metadata(key, {"tab_id": tab})
            else:
                log.read_messages_chained(key)
            assert _kept_index(log) == _fresh_index(root), (run, step, action, key, tab)


def test_two_interleaved_births_never_read_each_other(tmp_path):
    log = ConversationLog(tmp_path)
    log.append("dashboard:chat-old-1", "user", "old", tab_id="tab-old")
    assert log.read_messages_chained("dashboard:chat-old-1")
    _birth(log, "dashboard:chat-x-1", "tab-x")
    _birth(log, "dashboard:chat-y-1", "tab-y")
    log.append("dashboard:chat-x-1", "user", "for x")
    log.append("dashboard:chat-y-1", "user", "for y")
    assert log._read_projection.chained_keys("dashboard:chat-x-1") == ["dashboard:chat-x-1"]
    assert log._read_projection.chained_keys("dashboard:chat-y-1") == ["dashboard:chat-y-1"]
    assert [m["content"] for m in log.read_messages_chained("dashboard:chat-x-1")] == ["for x"]
    assert [m["content"] for m in log.read_messages_chained("dashboard:chat-y-1")] == ["for y"]


def test_reopening_a_chat_with_a_tab_chain_reads_the_same_history(tmp_path):
    log = ConversationLog(tmp_path)
    log.append("dashboard:chat-t-1", "user", "first session", tab_id="tab-t")
    log.append("dashboard:chat-t-1", "assistant", "first reply")
    assert log.read_messages_chained("dashboard:chat-t-1")
    # The tab's next session is born through session control, then written to.
    _birth(log, "dashboard:chat-t-2", "tab-t")
    log.append("dashboard:chat-t-2", "user", "second session")
    kept = [m["content"] for m in log.read_messages_chained("dashboard:chat-t-2")]
    fresh = [
        m["content"] for m in ConversationLog(tmp_path).read_messages_chained("dashboard:chat-t-2")
    ]
    assert kept == fresh == ["first session", "first reply", "second session"]


def _peer_segment(tmp_path) -> None:
    """Another writer of the same history creates a transcript of ``tab-t``."""
    ConversationLog(tmp_path).append("dashboard:chat-t-2", "user", "peer", tab_id="tab-t")


@pytest.mark.parametrize("write", ["append", "birth"])
@pytest.mark.parametrize("known_tab", [True, False])
def test_a_local_segment_does_not_hide_a_peers(tmp_path, write, known_tab):
    log = ConversationLog(tmp_path)
    log.append("dashboard:chat-old-1", "user", "old", tab_id="tab-old")
    if known_tab:
        log.append("dashboard:chat-t-1", "user", "first", tab_id="tab-t")
    assert log.read_messages_chained("dashboard:chat-old-1")
    _peer_segment(tmp_path)
    key = "dashboard:chat-t-3"
    if write == "birth":
        _birth(log, key, "tab-t")
        log.append(key, "user", "local")
    else:
        log.append(key, "user", "local", tab_id="tab-t")
    kept = [m["content"] for m in log.read_messages_chained(key)]
    assert kept == [*(["first"] if known_tab else []), "peer", "local"]
    assert _kept_index(log) == _fresh_index(tmp_path)


def test_a_declined_rewrite_puts_no_tab_id_in_the_index(tmp_path):
    """A legacy transcript that starts with a message takes no metadata line, so a tab id
    named for it is on no disk and in no chain."""
    log = ConversationLog(tmp_path)
    log.append("dashboard:chat-t-1", "user", "first", tab_id="tab-t")
    legacy = log._path("dashboard:chat-legacy-1")
    legacy.write_text('{"role": "user", "content": "legacy"}\n', encoding="utf-8")
    assert log.read_messages_chained("dashboard:chat-t-1")
    log.update_metadata("dashboard:chat-legacy-1", {"tab_id": "tab-t"})
    assert "tab-t" not in legacy.read_text(encoding="utf-8")
    assert log._tab_id_index is not None
    assert _kept_index(log) == _fresh_index(tmp_path)


def test_a_save_under_the_same_tab_id_heals_an_index_that_missed_a_file(tmp_path, monkeypatch):
    """Two segments of one tab, one unreadable at the rebuild: the next save of the other
    drops the index, as on main, so the next read finds both."""
    first, second = "dashboard:chat-t-1", "dashboard:chat-t-2"
    log = ConversationLog(tmp_path)
    log.append(first, "user", "older", tab_id="tab-t")
    log.append(second, "user", "newer", tab_id="tab-t")
    real = log._read_metadata_status
    stem = log._path(first).stem  # the spelling the rebuild reads by
    with monkeypatch.context() as patched:
        patched.setattr(
            log, "_read_metadata_status", lambda k, *a: ({}, False) if k == stem else real(k, *a)
        )
        log._tab_id_by_key.clear()
        with log._lock:
            log._rebuild_tab_id_index()
        assert log._tab_id_index == {"tab-t": [second]}
    log.update_metadata(second, {"tab_id": "tab-t"})
    assert [m["content"] for m in log.read_messages_chained(second)] == ["older", "newer"]


@pytest.mark.parametrize("raises", [False, True])
@pytest.mark.parametrize("write", ["append", "birth", "save"])
def test_a_transcript_unreadable_at_the_rebuild_is_not_left_out(
    tmp_path, monkeypatch, write, raises
):
    """A file the rebuild could not read may hold any tab id: the next segment of its tab
    is not added in place beside it, so the next read finds both, as on main."""
    first, second = "dashboard:chat-t-1", "dashboard:chat-t-2"
    ConversationLog(tmp_path).append(first, "user", "older", tab_id="tab-t")
    log = ConversationLog(tmp_path)
    real = log._read_metadata_status
    # The rebuild reads by file stem, the spelling the listing caches under.
    stem = log._path(first).stem

    def held(key, *args, **kwargs):
        if key not in (first, stem):
            return real(key, *args, **kwargs)
        if raises:
            raise OSError("held open by another program")
        return {}, False

    with monkeypatch.context() as patched:
        patched.setattr(log, "_read_metadata_status", held)
        with log._lock:
            log._rebuild_tab_id_index()
        assert log._tab_id_index == {}

    if write == "append":
        log.append(second, "user", "newer", tab_id="tab-t")
    elif write == "birth":
        _birth(log, second, "tab-t")
        log.append(second, "user", "newer")
    else:  # a slot save writes its file itself, then names the tab id
        ConversationLog(tmp_path).append(second, "user", "newer", tab_id="tab-t")
        log.note_tab_id(second, "tab-t")
    assert [m["content"] for m in log.read_messages_chained(second)] == ["older", "newer"]
    assert _kept_index(log) == _fresh_index(tmp_path)
