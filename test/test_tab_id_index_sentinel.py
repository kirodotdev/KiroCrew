"""note_tab_id updates the tab_id chain index in place without hiding sibling keys.

Calling invalidate_tab_id_cache() on every slot save would throw the whole
tab_id -> [keys] index away and make the next chained read re-glob the session directory and
re-open every dashboard_chat-*.jsonl to rebuild a mapping a content-only save never changes.
note_tab_id updates just the affected entry instead.

The hazard it has to avoid is appending onto an entry that is present but empty. That forges a
one-key index entry which reads as authoritative, so the chained read takes the warm path and
never rescans -- hiding every sibling key under that tab_id. Hence `not keys` rather than
`keys is None`.

On this tree an empty-list value is not reachable from production code: _rebuild_tab_id_index
only ever setdefault()s a list it immediately appends to, and read_messages_chained deliberately
plants no [] sentinel (it uses index.get(tid, []) without storing). The empty-entry case below is
therefore a defensive pin on the guard's form, not a reproduction of a live defect. The absent-tid
case IS reachable and is what makes the guard load-bearing today.
"""

from __future__ import annotations

import os
import random
from pathlib import Path

import pytest

from kiro_crew import history_patience, history_tab_chains
from kiro_crew.history import (
    _TAB_ID_INDEX_GLOB,
    ConversationLog,
    can_hold_tab_id_index_entry,
    transcript_stem,
)
from kiro_crew.testing.wait import wait_until


class TestTabIdIndexSentinel:
    def test_note_tab_id_on_empty_entry_keeps_sibling_keys_reachable(self, tmp_path):
        """An entry that is present but empty must invalidate, never be appended to."""
        log = ConversationLog(tmp_path)
        log.append("dashboard:chat-1", "user", "from one", tab_id="T")
        log.append("dashboard:chat-2", "user", "from two", tab_id="T")

        # Present-and-empty, not absent -- the state a `keys is None` guard would walk straight past.
        log._tab_id_index = {"T": []}

        log.note_tab_id("dashboard:chat-1", "T")

        contents = [m["content"] for m in log.read_messages_chained("dashboard:chat-1")]
        # Without the fix the empty entry was appended to, so the chained read took the warm
        # one-key path and never rescanned for the sibling: contents would be ["from one"].
        assert "from one" in contents
        assert "from two" in contents

    def test_note_tab_id_invalidates_when_tab_id_absent_from_index(self, tmp_path):
        """Reachable case: a save creating a tab_id's first file predates the built index."""
        log = ConversationLog(tmp_path)
        log.append("dashboard:chat-1", "user", "from one", tab_id="T")
        log.append("dashboard:chat-2", "user", "from two", tab_id="U")
        # An authoritative index built before the "U" file existed knows nothing of "U".
        log._tab_id_index = {"T": ["dashboard:chat-1"]}

        log.note_tab_id("dashboard:chat-2", "U")

        assert log._tab_id_index is None

    def test_absent_tab_id_invalidation_makes_the_sibling_reachable(self, tmp_path):
        """The consequence of that invalidation, asserted on its own so it can fail on its own.

        Kept separate from the assertion above because the index-state check would always fail
        first, leaving this one unreached and therefore unproven.
        """
        log = ConversationLog(tmp_path)
        log.append("dashboard:chat-1", "user", "from one", tab_id="T")
        log.append("dashboard:chat-2", "user", "from two", tab_id="U")
        log.append("dashboard:chat-3", "user", "from three", tab_id="U")
        log._tab_id_index = {"T": ["dashboard:chat-1"]}

        log.note_tab_id("dashboard:chat-2", "U")

        contents = [m["content"] for m in log.read_messages_chained("dashboard:chat-2")]
        # Left un-invalidated, "U" stays absent from the index, the chained read falls back to
        # reading chat-2's own file, and chat-3 is silently unreachable.
        assert "from three" in contents

    def test_note_tab_id_still_warms_a_populated_entry(self, tmp_path):
        """The optimisation itself: a populated entry is appended to, not thrown away."""
        log = ConversationLog(tmp_path)
        log.append("dashboard:chat-1", "user", "from one", tab_id="T")
        log.append("dashboard:chat-2", "user", "from two", tab_id="T")
        log._tab_id_index = {"T": ["dashboard:chat-1"]}

        log.note_tab_id("dashboard:chat-2", "T")

        # Appended in place rather than invalidated, so the entry is still warm and now complete.
        assert log._tab_id_index == {"T": ["dashboard:chat-1", "dashboard:chat-2"]}

    def test_note_tab_id_leaves_a_stale_index_stale(self, tmp_path):
        """A None index means "rebuild on next read"; warming it here would skip the rebuild."""
        log = ConversationLog(tmp_path)
        log.append("dashboard:chat-1", "user", "from one", tab_id="T")
        log._tab_id_index = None

        log.note_tab_id("dashboard:chat-1", "T")

        assert log._tab_id_index is None

    def test_note_tab_id_is_idempotent_for_an_already_indexed_key(self, tmp_path):
        """Repeated saves of one slot must not grow its chain entry with duplicates."""
        log = ConversationLog(tmp_path)
        log.append("dashboard:chat-1", "user", "from one", tab_id="T")
        log._tab_id_index = {"T": ["dashboard:chat-1"]}

        log.note_tab_id("dashboard:chat-1", "T")
        log.note_tab_id("dashboard:chat-1", "T")

        assert log._tab_id_index == {"T": ["dashboard:chat-1"]}

    def test_note_tab_id_without_a_tab_id_invalidates(self, tmp_path):
        """No tab_id to index against, so keep the old unconditional invalidation."""
        log = ConversationLog(tmp_path)
        log.append("dashboard:chat-1", "user", "from one", tab_id="T")
        log._tab_id_index = {"T": ["dashboard:chat-1"]}

        log.note_tab_id("dashboard:chat-1", None)

        assert log._tab_id_index is None


class TestChannelKeyedSaveIsNoOp:
    """A save the index rebuild never scans must not invalidate the warm index.

    _rebuild_tab_id_index only globs dashboard_chat-*.jsonl, so a channel-keyed transcript
    (slack:<ts> writes slack_<ts>.jsonl) can never hold an index entry. Its tab_id is therefore
    always absent, which without the guard sent every channel-tab flush down the
    invalidate_tab_id_cache() arm and restored the per-save rescan this change removes.

    Each consequence is asserted in its own test: the runner stops at the first failing
    assertion, so siblings sharing a test body would go unproven.
    """

    def test_channel_keyed_save_leaves_warm_index_warm(self, tmp_path):
        """The index must still be a live mapping, not the None staleness sentinel."""
        log = ConversationLog(tmp_path)
        log.append("dashboard:chat-1", "user", "from one", tab_id="T")
        log._tab_id_index = {"T": ["dashboard:chat-1"]}

        log.note_tab_id("slack:1786000000.1", "CHANNELTAB")

        assert log._tab_id_index is not None

    def test_channel_keyed_save_leaves_index_contents_untouched(self, tmp_path):
        """Separate assertion: the mapping is not merely non-None but unchanged."""
        log = ConversationLog(tmp_path)
        log.append("dashboard:chat-1", "user", "from one", tab_id="T")
        log._tab_id_index = {"T": ["dashboard:chat-1"]}

        log.note_tab_id("slack:1786000000.1", "CHANNELTAB")

        assert log._tab_id_index == {"T": ["dashboard:chat-1"]}

    def test_dashboard_keyed_save_still_appends(self, tmp_path):
        """Positive control: the guard must not swallow the case the method exists for."""
        log = ConversationLog(tmp_path)
        log.append("dashboard:chat-1", "user", "from one", tab_id="T")
        log.append("dashboard:chat-2", "user", "from two", tab_id="T")
        log._tab_id_index = {"T": ["dashboard:chat-1"]}

        log.note_tab_id("dashboard:chat-2", "T")

        assert log._tab_id_index == {"T": ["dashboard:chat-1", "dashboard:chat-2"]}

    def test_guard_admits_a_key_the_rebuild_glob_matches(self):
        """Pin the guard to the glob so the two cannot drift apart silently."""
        prefix = _TAB_ID_INDEX_GLOB.split("*", 1)[0]

        assert transcript_stem("dashboard:chat-1").startswith(prefix)

    def test_guard_admits_dashboard_keys(self):
        assert can_hold_tab_id_index_entry("dashboard:chat-1") is True

    def test_guard_rejects_channel_keys(self):
        assert can_hold_tab_id_index_entry("slack:1786000000.1") is False


def test_random_writes_leave_the_chains_a_fresh_build_finds(tmp_path, monkeypatch):
    """A second process's writes too. A chat's first tab id builds nothing."""
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 900)  # appends rotate
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 2)
    rng, log, tabs, builds = random.Random(64), ConversationLog(tmp_path), {}, []
    build = log._rebuild_tab_id_index
    monkeypatch.setattr(log, "_rebuild_tab_id_index", lambda: (builds.append(1), build()))
    keys = [f"dashboard:chat-{slot}-0" for slot in range(12)]
    for step in range(300):
        kind = rng.choice(["tab", "close", "row", "other", "delete"])
        slot, tab, before = rng.randrange(12), f"tab-{rng.randrange(30)}", len(builds)
        key, path = keys[slot], log._path(keys[slot])
        first = kind in ("tab", "close") and tabs.get(key, tab) == tab
        if kind == "tab":
            log.update_metadata_if(key, {"tab_id": tab}, lambda _: True)
        elif kind == "close":
            log.update_metadata(key, {"tab_id": tab, "closed": True})
        elif kind == "row":
            log.append(key, "user", "x" * 500)
        elif kind == "other":
            path.write_text('{"_type": "metadata", "tab_id": "%s"}\n' % tab)
            os.utime(path, ns=(step, step))
            log.list_sessions_current()
        else:
            log.delete_session(key)
            keys[slot] = f"dashboard:chat-{slot}-{step}"
        if kind != "row":
            tabs[key] = tab
        fresh = ConversationLog(tmp_path)
        for key in keys:
            assert log.chained_keys(key) == fresh.chained_keys(key)
        assert not first or len(builds) <= max(before, 1)


def test_a_new_tab_after_a_partial_build_has_it_built_again(tmp_path):
    log = ConversationLog(tmp_path)
    log.append("dashboard:chat-1", "user", "one", tab_id="T")
    log.chained_keys("dashboard:chat-1")
    log._read_projection._partial = True
    log.note_tab_id("dashboard:chat-2", "U")
    assert log._tab_id_index is None


@pytest.mark.skipif(os.name == "nt", reason="st_ctime is the creation time there")
def test_a_chat_that_moved_in_place_leaves_its_old_chain(tmp_path):
    """The file keeps its size, time and inode, so only its change time tells."""
    log, stays, moves = ConversationLog(tmp_path), "dashboard:chat-1", "dashboard:chat-2"
    for key in (stays, moves):
        log.append(key, "user", "one", tab_id="tab-a")
    log.list_sessions_current()
    assert log.chained_keys(stays) == [stays, moves]
    path = log._path(moves)
    before, moved = path.stat(), path.read_bytes().replace(b"tab-a", b"tab-b")

    def rewritten() -> bool:
        path.write_bytes(moved)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        return path.stat().st_ctime_ns != before.st_ctime_ns

    wait_until(rewritten)
    log.list_sessions_current()
    assert log.chained_keys(stays) == [stays]
    assert log.chained_keys(moves) == [moves]


def test_the_listing_notes_nothing_while_there_is_no_index(tmp_path):
    """The next build reads every file, and a listing can find thousands before it."""
    log = ConversationLog(tmp_path)
    for slot in range(3):
        log.append(f"dashboard:chat-{slot}", "user", "one", tab_id=f"T{slot}")
    log.list_sessions_current()
    assert log._read_projection._found == {}
    assert log.chained_keys("dashboard:chat-1") == ["dashboard:chat-1"]
    log.invalidate_tab_id_cache()
    log._read_projection.found_tab("dashboard_chat-9", "U")
    assert log._read_projection._found == {}


def test_the_listing_notes_only_a_tab_that_an_index_can_hold(tmp_path):
    """Another note would have the index built for each message of a chat on a channel."""
    log = ConversationLog(tmp_path)
    log.append("dashboard:chat-1", "user", "one", tab_id="T")
    assert log.chained_keys("dashboard:chat-1") == ["dashboard:chat-1"]
    log._read_projection.found_tab("slack_1786000000.1", "T")
    log._read_projection.found_tab("dashboard_chat-9", "")
    assert log._read_projection._found == {}


def test_a_tab_id_too_long_to_keep_has_the_index_built_again(tmp_path):
    log, long = ConversationLog(tmp_path), "U" * 1000
    log.append("dashboard:chat-1", "user", "one", tab_id="T")
    assert log.chained_keys("dashboard:chat-1") == ["dashboard:chat-1"]
    log._path("dashboard:chat-9").write_text('{"_type": "metadata", "tab_id": "%s"}\n' % long)
    log._read_projection.found_tab("dashboard_chat-9", long)
    assert log._read_projection._found == {"": ""}
    assert log.chained_keys("dashboard:chat-1") == ["dashboard:chat-1"]
    assert log._tab_id_index is not None and long in log._tab_id_index


def test_a_build_that_ends_while_the_listing_asks_loses_no_tab(tmp_path, monkeypatch):
    """The listing asks for the build's mark first, and a build takes it down last: so the
    listing sees the one or the other."""
    log = ConversationLog(tmp_path)
    log.append("dashboard:chat-1", "user", "one", tab_id="T")
    reads, marks = log._read_projection, []

    def none_yet_and_then_it_ends(_log):
        reads._building = False

    def stored(_log, index):
        marks.append((index, reads._building))

    with monkeypatch.context() as patch:
        patch.setattr(ConversationLog, "_tab_id_index", property(None, stored), raising=False)
        log._rebuild_tab_id_index()
        assert marks == [({"T": ["dashboard:chat-1"]}, True)] and not reads._building
        reads._building = True
        ends = property(none_yet_and_then_it_ends)
        patch.setattr(ConversationLog, "_tab_id_index", ends, raising=False)
        reads.found_tab("dashboard_chat-9", "U")
    assert list(reads._found.values()) == ["U"]


def test_a_build_that_gives_up_leaves_the_listing_nothing_to_note(tmp_path, monkeypatch):
    """It ended without an index, so the next build reads every file again."""
    log, key = ConversationLog(tmp_path), "dashboard:chat-1"
    log.append(key, "user", "one", tab_id="T")

    def no_answer(*_args, **_kwargs):
        raise history_patience.FolderNotAnswering("the files gave no answer")

    with monkeypatch.context() as patch:
        patch.setattr(history_patience, "read_each", no_answer)
        with pytest.raises(history_patience.FolderNotAnswering):
            log._rebuild_tab_id_index()
    log._read_projection.found_tab("dashboard_chat-9", "U")
    assert log._read_projection._found == {}
    assert log.chained_keys(key) == [key]


def test_what_the_old_index_holds_is_noted_while_a_new_one_is_built(tmp_path, monkeypatch):
    """The new one lacks it when its file gives the build no answer and answers the listing."""
    log, inner = ConversationLog(tmp_path), history_patience.read_each
    for slot in (1, 2):
        log.append(f"dashboard:chat-{slot}", "user", "one", tab_id="T")
    both = log.chained_keys("dashboard:chat-1")

    def without_the_second(*args, **kwargs):
        read = inner(*args, **kwargs)
        log._read_projection.found_tab("dashboard_chat-2", "T")
        return [(path, tab if path.stem == "dashboard_chat-1" else None) for path, tab in read]

    with monkeypatch.context() as patch:
        patch.setattr(history_patience, "read_each", without_the_second)
        log._rebuild_tab_id_index()
    assert log._tab_id_index == {"T": ["dashboard:chat-1"]}
    assert log.chained_keys("dashboard:chat-1") == both == ["dashboard:chat-1", "dashboard:chat-2"]


@pytest.mark.parametrize("room", [1, 0])
@pytest.mark.parametrize("during", ["a read", "a build", "the build's look at the folder"])
def test_a_tab_the_listing_finds_meanwhile_takes_no_chain_away(tmp_path, monkeypatch, during, room):
    """The listing takes no lock, so it can read another process's new file at any step."""
    monkeypatch.setattr(history_tab_chains, "_METADATA_CACHE_MAX", room)
    log, new = ConversationLog(tmp_path), "dashboard:chat-9"
    for slot in (1, 2):
        log.append(f"dashboard:chat-{slot}", "user", "one", tab_id="T")
    reads, both = log._read_projection, log.chained_keys("dashboard:chat-1")
    steps = {"a read": (reads, "_lacks"), "a build": (history_patience, "read_each")}
    owner, step = steps.get(during, (Path, "glob"))
    inner, path = getattr(owner, step), log._path(new)

    def and_the_listing_finds_it(*args, **kwargs):
        seen = list(inner(*args, **kwargs)) if step == "glob" else None
        path.write_text('{"_type": "metadata", "tab_id": "U"}\n')
        reads.found_tab(path.stem, "U")
        return inner(*args, **kwargs) if seen is None else seen

    with monkeypatch.context() as patch:
        patch.setattr(owner, step, and_the_listing_finds_it)
        if during != "a read":
            log.invalidate_tab_id_cache()
        assert log.chained_keys("dashboard:chat-1") == both and len(both) == 2
    assert log.chained_keys("dashboard:chat-1") == both
    assert log.chained_keys(new) == log._tab_id_index["U"]


def test_found_files_that_are_gone_again_cost_one_build(tmp_path, monkeypatch):
    log, key, builds = ConversationLog(tmp_path), "dashboard:chat-1", []
    log.append(key, "user", "one", tab_id="T")
    assert log.chained_keys(key) == [key]
    build = log._rebuild_tab_id_index
    monkeypatch.setattr(log, "_rebuild_tab_id_index", lambda: (builds.append(1), build()))
    monkeypatch.setattr(history_tab_chains, "_METADATA_CACHE_MAX", 2)
    for gone in range(5):
        log._read_projection.found_tab(f"dashboard_chat-9{gone}", "U")
    assert len(log._read_projection._found) == 3, "two of them, and one note for the others"
    assert [log.chained_keys(key) for _ in range(5)] == [[key]] * 5
    assert builds == [1]


def test_a_folder_that_looked_empty_is_listed_again(tmp_path, monkeypatch):
    """A folder that cannot be listed (no file descriptor is free) looks like an empty one."""
    log, first, second = ConversationLog(tmp_path), "dashboard:chat-1", "dashboard:chat-2"
    log.append(first, "user", "one", tab_id="T")
    log.append(second, "user", "two", tab_id="T")
    assert log.chained_keys(second) == [first, second]
    log.invalidate_tab_id_cache()
    with monkeypatch.context() as patch:
        patch.setattr(type(tmp_path), "glob", lambda *_args: iter(()))
        assert log.chained_keys(first) == []
    log.note_tab_id(second, "T")
    assert log.chained_keys(second) == [first, second]
