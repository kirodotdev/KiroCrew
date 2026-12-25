"""A transcript created with a tab id joins a built tab-id index in place.

The index is a snapshot of every ``dashboard_chat-*`` transcript, rebuilt by globbing
and statting them all under the log's lock. Dropping it on every created transcript
made each new chat's first chained read rebuild it, so a burst of chats paid one full
scan per chat, every chained read waiting behind each. A created file is the one entry
a built index lacks, so it is added where the rebuild would put it.
"""

from __future__ import annotations

import pytest

from kiro_crew import history_projection_reads as hpr
from kiro_crew.history import ConversationLog

# The in-place index is Runtime Fabric behaviour; ``test_off_*`` pin main's drops.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _counting_rebuilds(monkeypatch) -> list[int]:
    count = [0]
    real = hpr.TranscriptReadProjection._rebuild_tab_id_index

    def counting(self):
        count[0] += 1
        return real(self)

    monkeypatch.setattr(hpr.TranscriptReadProjection, "_rebuild_tab_id_index", counting)
    return count


def test_a_new_chat_does_not_rebuild_a_built_index(tmp_path, monkeypatch):
    log = ConversationLog(tmp_path)
    for i in range(5):
        log.append(f"dashboard:chat-old{i}-1", "user", "hi", tab_id=f"tab-old{i}")
    rebuilds = _counting_rebuilds(monkeypatch)
    assert log.read_messages_chained("dashboard:chat-old0-1")
    assert rebuilds[0] == 1
    for i in range(3):
        key = f"dashboard:chat-new{i}-1"
        log.append(key, "user", f"m{i}", tab_id=f"tab-new{i}")
        assert [m["content"] for m in log.read_messages_chained(key)] == [f"m{i}"]
    assert rebuilds[0] == 1


def test_a_created_key_takes_the_place_a_rebuild_gives_it(tmp_path, monkeypatch):
    """Two sessions of one tab: the chain is in filename order whichever way it is built."""
    log = ConversationLog(tmp_path)
    log.append("dashboard:chat-b-2", "user", "second", tab_id="tab-x")
    assert log.read_messages_chained("dashboard:chat-b-2")
    log.append("dashboard:chat-b-1", "user", "first", tab_id="tab-x")
    log.append("dashboard:chat-b", "user", "zeroth", tab_id="tab-x")
    incremental = log._read_projection.chained_keys("dashboard:chat-b-2")
    log.invalidate_tab_id_cache()
    assert log._read_projection.chained_keys("dashboard:chat-b-2") == incremental
    assert sorted(incremental) == ["dashboard:chat-b", "dashboard:chat-b-1", "dashboard:chat-b-2"]


def test_a_stale_index_is_still_rebuilt(tmp_path, monkeypatch):
    log = ConversationLog(tmp_path)
    log.append("dashboard:chat-s-1", "user", "one", tab_id="tab-s")
    rebuilds = _counting_rebuilds(monkeypatch)
    log.append("dashboard:chat-s-2", "user", "two", tab_id="tab-s")
    assert [m["content"] for m in log.read_messages_chained("dashboard:chat-s-2")] == [
        "one",
        "two",
    ]
    assert rebuilds[0] == 1


def test_rewriting_a_session_s_own_tab_id_keeps_the_index(tmp_path):
    """Every dashboard slot save writes the tab id the session already has."""
    log = ConversationLog(tmp_path)
    log.append("dashboard:chat-k-1", "user", "hi", tab_id="tab-k")
    assert log.read_messages_chained("dashboard:chat-k-1")
    assert log.update_metadata_if("dashboard:chat-k-1", {"tab_id": "tab-k"}, lambda _m: True)
    assert log._tab_id_index is not None
    assert log.update_metadata_if("dashboard:chat-k-1", {"tab_id": "tab-z"}, lambda _m: True)
    assert log._tab_id_index is None


def test_the_post_bind_warm_builds_the_index_once(tmp_path):
    """The first chained read after a restart finds the index built."""
    import asyncio
    from types import SimpleNamespace

    from kiro_crew.dashboard.server_runtime.maintenance import _kick_tab_index_warm

    log = ConversationLog(tmp_path)
    log.append("dashboard:chat-w-1", "user", "hi", tab_id="tab-w")
    log.invalidate_tab_id_cache()
    state = SimpleNamespace(conversation_log=log, _background_tasks=set())

    async def run() -> None:
        _kick_tab_index_warm(state)
        await asyncio.gather(*list(state._background_tasks))

    asyncio.run(run())
    assert log._tab_id_index == {"tab-w": ["dashboard:chat-w-1"]}


def test_a_save_naming_a_new_tab_id_joins_a_built_index(tmp_path, monkeypatch):
    """A slot save names its tab id (``note_tab_id``). A tab id the index does not
    hold yet dropped the whole index, so a ramp of new chats rebuilt it once per
    chat: 21% of the gateway's GIL time across a 2000-session ramp."""
    log = ConversationLog(tmp_path)
    for i in range(3):
        log.append(f"dashboard:chat-o{i}-1", "user", "hi", tab_id=f"tab-o{i}")
    assert log.read_messages_chained("dashboard:chat-o0-1")
    rebuilds = _counting_rebuilds(monkeypatch)
    log.append("dashboard:chat-n-1", "user", "hi")
    log.note_tab_id("dashboard:chat-n-1", "tab-n")
    assert log._tab_id_index is not None
    assert log._read_projection.chained_keys("dashboard:chat-o0-1") == ["dashboard:chat-o0-1"]
    assert rebuilds[0] == 0


def test_a_key_already_in_another_chain_still_drops_the_index(tmp_path):
    log = ConversationLog(tmp_path)
    log.append("dashboard:chat-m-1", "user", "hi", tab_id="tab-a")
    assert log.read_messages_chained("dashboard:chat-m-1")
    log.note_tab_id("dashboard:chat-m-1", "tab-b")
    assert log._tab_id_index is None


def test_update_metadata_with_the_same_tab_id_keeps_the_index(tmp_path):
    log = ConversationLog(tmp_path)
    log.append("dashboard:chat-u-1", "user", "hi", tab_id="tab-u")
    assert log.read_messages_chained("dashboard:chat-u-1")
    log.update_metadata("dashboard:chat-u-1", {"tab_id": "tab-u"})
    assert log._tab_id_index is not None
    log.update_metadata("dashboard:chat-u-1", {"tab_id": "tab-v"})
    assert log._tab_id_index is None


def test_another_unindexed_transcript_still_drops_the_index(tmp_path):
    """A transcript the index never saw may carry the same tab id: rebuild."""
    import shutil

    log = ConversationLog(tmp_path)
    log.append("dashboard:chat-p-1", "user", "hi", tab_id="tab-p")
    assert log.read_messages_chained("dashboard:chat-p-1")
    src = log._path("dashboard:chat-p-1")
    shutil.copy(src, src.with_name(src.name.replace("chat-p-1", "chat-q-1")))
    log.append("dashboard:chat-r-1", "user", "hi")
    log.note_tab_id("dashboard:chat-r-1", "tab-r")
    assert log._tab_id_index is None


def test_off_every_write_naming_a_tab_id_drops_a_built_index(tmp_path, monkeypatch):
    """Main: a created transcript, a save naming a tab id the index lacks, and a
    metadata write naming the same tab id each drop the index."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    log = ConversationLog(tmp_path)
    log.append("dashboard:chat-o-1", "user", "hi", tab_id="tab-o")
    writes = [
        lambda: log.append("dashboard:chat-o-2", "user", "hi", tab_id="tab-o"),
        lambda: log.note_tab_id("dashboard:chat-o-3", "tab-new"),
        lambda: log.update_metadata("dashboard:chat-o-1", {"tab_id": "tab-o"}),
        lambda: log.update_metadata_if("dashboard:chat-o-1", {"tab_id": "tab-o"}, lambda _m: True),
    ]
    for write in writes:
        assert log.read_messages_chained("dashboard:chat-o-1")
        assert log._tab_id_index is not None
        write()
        assert log._tab_id_index is None
