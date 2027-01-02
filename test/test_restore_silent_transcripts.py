"""One transcript whose ``open`` never returns costs the start that chat, and nothing else.

The file is stuck where a real one is: in ``open``, on whatever thread asks. It can belong to
an open chat, to a chat closed long ago, or to one a healthy chat is read together with. In
each case every other chat comes back and what waits for the last chat goes on.
"""

from __future__ import annotations

import asyncio
import json
import math
import threading

import pytest
from restore_window_helpers import (
    FILED,
    A,
    B,
    C,
    SilentTranscripts,
    close_tab,
    next_start,
    no_pause_between_tries,
    no_search_after_the_restore,
    open_also,
    registry_keys,
    restore,
    saved_home,
    take_out_of_the_registry,
    write_chat,
)

from kiro_crew import (
    channel_transcript_migration,
    history,
    history_index,
    history_patience,
    history_vectors,
    sqlite_wal,
)
from kiro_crew.dashboard import (
    boot_tabs,
    chat_persistence,
    late_merges,
    owed_tabs,
    restore_files,
)
from kiro_crew.dashboard import server as srv
from kiro_crew.dashboard import (
    tab_restore,
)
from kiro_crew.dashboard.slot_persistence import restore_inputs
from kiro_crew.testing.wait import async_wait_until, await_until

OLD = "chat-9-1700000009"


@pytest.fixture
def home(tmp_path, monkeypatch):
    found = saved_home(tmp_path, monkeypatch)
    for number, key in enumerate((A, B, C)):
        # The tab names its chain, as every chat's line does.
        write_chat(found, key, tab_id=f"tab-{number}")
    return found


@pytest.fixture
def silent(monkeypatch):
    found = SilentTranscripts(monkeypatch)
    yield found
    found.end()


async def _start(home, **cfg):
    """The start as the gateway makes it, to the end of its restore."""
    state = next_start(home)
    boot_tabs.kick(state)
    task = tab_restore.start(state, lambda _on_screen: restore(state, **cfg))
    tab_restore.serving(state, lambda: None)
    await await_until(task, what="the restore")
    return state


def _the_last_run_saved_its_heads(home) -> None:
    log = next_start(home).conversation_log
    log.list_sessions_indexed()
    assert log._listing_index.save()


async def _everything_goes_on(state) -> None:
    ended = await await_until(
        asyncio.create_task(tab_restore.wait_until_over(state, asyncio.Event())), what="the barrier"
    )
    assert ended == tab_restore.DONE
    assert owed_tabs.over(state)


@pytest.mark.asyncio
@pytest.mark.parametrize("which", [A, B, C])
async def test_an_open_chat_whose_file_is_silent(home, silent, which):
    silent.add(which)
    state = await _start(home)
    assert set(state._slots) == {A, B, C} - {which}
    await _everything_goes_on(state)
    # Told, and tried again by the next start.
    assert state.unrestored_slot_notice["keys"] == [which]
    await asyncio.to_thread(state._persist_open_slots)
    assert set(registry_keys(home)) == {A, B, C}


@pytest.mark.asyncio
@pytest.mark.parametrize("which", [A, B, C])
async def test_an_open_chat_whose_file_answers_late_is_back(home, silent, which):
    """The index of the tabs goes on without the file after 3 s, and the pass for the chats on
    screen after 5. Its own chat waits for it longer than either."""
    silent.add_files(f"dashboard_{which}.jsonl", takes=8.0)
    state = await _start(home)
    assert set(state._slots) == {A, B, C}
    assert state.unrestored_slot_notice["keys"] == []


@pytest.mark.asyncio
async def test_a_chat_closed_long_ago_whose_file_is_silent(home, silent):
    write_chat(home, OLD, closed=True, closed_at=1.0, tab_id="old")
    silent.add(OLD)
    state = await _start(home)
    assert set(state._slots) == {A, B, C}
    await _everything_goes_on(state)
    assert state.unrestored_slot_notice["keys"] == []


@pytest.mark.asyncio
async def test_a_silent_file_is_asked_once_and_not_once_per_pass(home, silent):
    write_chat(home, OLD, closed=True, closed_at=1.0, tab_id="old")
    silent.add(OLD)
    state = await _start(home, restore_sessions=True)
    await _everything_goes_on(state)
    # The tab index and the listing each go over every transcript.
    assert list(silent.opens.values()) == [1]


@pytest.mark.asyncio
@pytest.mark.parametrize("answers_first", [False, True], ids=["silent", "half-way"])
async def test_healthy_chats_behind_one_stuck_file_are_not_the_folder(
    home, silent, monkeypatch, answers_first
):
    """Each of four chats waits for a file it is read together with. That is one file: the
    start goes on without the four, and with every other chat."""
    no_pause_between_tries(monkeypatch)
    write_chat(home, OLD, closed=True, closed_at=1.0, tab_id="shared")
    others = [f"chat-2{at}-170000002{at}" for at in range(4)]
    for key in others:
        write_chat(home, key, tab_id="shared")
    open_also(home, *others)
    # What it saved says that they are read together.
    await asyncio.to_thread(_the_last_run_saved_its_heads, home)
    if answers_first:
        silent.stops_half_way(f"dashboard_{OLD}.jsonl")
    else:
        silent.add(OLD)
    state = await _start(home)
    await _everything_goes_on(state)
    assert set(state._slots) == {A, B, C}
    assert state.unrestored_slot_notice["keys"] == sorted(others)


@pytest.mark.asyncio
async def test_a_chat_read_together_with_a_file_that_answers_late_is_back(home, silent):
    write_chat(home, OLD, closed=True, closed_at=1.0, tab_id="tab-1")
    await asyncio.to_thread(_the_last_run_saved_its_heads, home)
    silent.add_files(f"dashboard_{OLD}.jsonl", takes=8.0)
    state = await _start(home)
    assert set(state._slots) == {A, B, C}
    rows = state.conversation_log.read_messages_chained("dashboard:" + B)
    assert {f"hello {B}", f"hello {OLD}"} <= {row["content"] for row in rows}


@pytest.mark.asyncio
async def test_the_tabs_past_the_budget_are_counted_without_a_silent_file(
    home, silent, monkeypatch
):
    monkeypatch.setattr(chat_persistence, "RESTORE_SLOT_BUDGET", 2)
    silent.add(B)
    state = await _start(home)
    # B takes no place in the budget, and C has the one it would have taken.
    assert set(state._slots) == {A, C}
    await _everything_goes_on(state)


#: What makes a chat open though no registry lists it.
_OPEN = pytest.mark.parametrize("mark", [{"folder_id": "f1"}, {"pinned": True}], ids=list)


@pytest.mark.asyncio
@_OPEN
async def test_a_filed_or_pinned_chat_whose_file_is_silent_is_told_and_kept(home, silent, mark):
    write_chat(home, FILED, tab_id="filed", **mark)
    # So the listing knows the chat without asking its file.
    await asyncio.to_thread(_the_last_run_saved_its_heads, home)
    silent.add(FILED)
    state = await _start(home)
    assert set(state._slots) == {A, B, C}
    await _everything_goes_on(state)
    assert state.unrestored_slot_notice["keys"] == [FILED]
    await asyncio.to_thread(state._persist_open_slots)
    assert FILED in registry_keys(home)


@pytest.mark.asyncio
@_OPEN
@pytest.mark.parametrize("answers", [True, False])
async def test_a_filed_or_pinned_chat_nobody_knew_is_back_when_its_file_answers(
    home, silent, mark, answers
):
    """The last run left no head of it, so the listing goes on without it as well."""
    write_chat(home, FILED, tab_id="filed", **mark)
    silent.add_files(f"dashboard_{FILED}.jsonl", takes=8.0 if answers else math.inf)
    state = await _start(home)
    assert set(state._slots) == {A, B, C} | ({FILED} if answers else set())
    await _everything_goes_on(state)
    # With no answer nobody can say that it was open.
    assert state.unrestored_slot_notice["keys"] == []
    assert silent.now == (8.0 if answers else history_patience.ANSWER_LIMIT_S)


def _unreadable() -> tuple[dict, bool]:
    return {}, False


def _raises() -> tuple[dict, bool]:
    raise PermissionError("the scanner")


#: What the reads of a line that cannot be read give, one after the other; the last one stays.
_NO_LINE = pytest.mark.parametrize(
    "reads",
    [(_unreadable,), (_raises,), (_unreadable, _raises)],
    ids=["unreadable", "raises", "raises later"],
)


def _cannot_be_read(state, monkeypatch, name: str, reads) -> None:
    log = state.conversation_log
    real = log.get_metadata_status
    left = list(reads)

    def _status(key: str) -> tuple[dict, bool]:
        if name not in key:
            return real(key)
        return (left.pop(0) if len(left) > 1 else left[0])()

    monkeypatch.setattr(log, "get_metadata_status", _status)


@pytest.mark.asyncio
@_NO_LINE
@_OPEN
async def test_a_filed_or_pinned_chat_that_cannot_be_read_is_not_closed(
    home, monkeypatch, mark, reads
):
    write_chat(home, FILED, **mark)
    state = next_start(home)
    _cannot_be_read(state, monkeypatch, FILED, reads)
    await restore(state)
    assert FILED not in state._slots
    assert state.unrestored_slot_notice["keys"] == [FILED]
    assert await owed_tabs.wait_for_tab(state, FILED, 0) == owed_tabs.LOADING


@pytest.mark.asyncio
@_NO_LINE
async def test_an_older_session_that_cannot_be_read_stays_an_older_session(
    home, monkeypatch, reads
):
    """Nobody had it open, so it is not missing and must not open at the next start."""
    write_chat(home, OLD)
    state = next_start(home)
    _cannot_be_read(state, monkeypatch, OLD, reads)
    await restore(state)
    assert (state.unrestored_slot_notice or {}).get("keys", []) == []
    assert await owed_tabs.wait_for_tab(state, OLD, 0) == owed_tabs.ABSENT
    await asyncio.to_thread(state._persist_open_slots)
    assert OLD not in registry_keys(home)


@pytest.mark.asyncio
async def test_a_folder_that_cannot_be_listed_is_an_error(home, monkeypatch):
    """No session listed is not "every filed chat is closed"."""
    no_pause_between_tries(monkeypatch)
    state = next_start(home)
    monkeypatch.setattr(state.conversation_log, "list_sessions_status", lambda: ([], False))
    monkeypatch.setattr(state.conversation_log, "listing_identities", lambda: None)
    with pytest.raises(restore_files.FolderNotAnswering):
        await restore(state)
    assert not owed_tabs.over(state)


@pytest.mark.asyncio
async def test_a_silent_registry_ends_the_start_and_does_not_hold_it(home, monkeypatch, silent):
    no_pause_between_tries(monkeypatch)
    monkeypatch.setattr(boot_tabs, "_read_registry", silent.hold)
    state = next_start(home)
    with pytest.raises(OSError):
        await restore(state)
    assert await owed_tabs.wait_for_tab(state, A, 0) == owed_tabs.LOADING


# ── The leftover copy of a channel's chat ──

#: Slack conversations. Each has a leftover dashboard copy with a turn of its own.
SLACK = [f"slack_170000001{at}.000100" for at in range(5)]


def _write_rows(home, stem: str, *rows: tuple[str, int], **meta: str) -> None:
    """The transcript *stem*, with a message of the person at each hour."""
    lines: list[dict] = [{"_type": "metadata", "title": stem, **meta}]
    lines += [
        {"role": "user", "content": text, "ts": f"2026-08-01T{hour}:00:00+00:00"}
        for text, hour in rows
    ]
    text = "".join(json.dumps(line) + "\n" for line in lines)
    (home / "sessions" / f"{stem}.jsonl").write_text(text, encoding="utf-8")


def _slack_chat_with_a_copy(home, key: str) -> None:
    first = ("from slack", 10)
    _write_rows(home, key, first, linked_session_key=key.replace("_", ":", 1))
    _write_rows(home, f"dashboard_{key}", first, ("from the tab", 11))
    open_also(home, key)


@pytest.fixture
def slack(home, monkeypatch):
    # The late merges delete their copies at once, and each delete truncates the WAL of the
    # search stores. SQLite answers a checkpoint beside another one with busy at once, so here
    # they take turns: these tests are about which copies a start merges and when.
    one_at_a_time = threading.Lock()

    def _in_turn(conn, **kwargs) -> bool:
        with one_at_a_time:
            return sqlite_wal.wal_truncated(conn, **kwargs)

    for store in (history_index, history_vectors):
        monkeypatch.setattr(store, "wal_truncated", _in_turn)
    for key in SLACK:
        _slack_chat_with_a_copy(home, key)
    return home


async def _start_after_the_merge(home):
    state = next_start(home)
    state.crewmate_prune_settled.set()
    await restore(state, passes=lambda: srv._converge_channel_transcripts(state))
    return state


def _with_the_turn_of_the_copy(state) -> list[str]:
    """The Slack chats that are back with both turns."""
    whole = ["from slack", "from the tab"]
    log = state.conversation_log
    back = [key for key in SLACK if key in state._slots]
    return [key for key in back if [row["content"] for row in log.read_messages(key)] == whole]


@pytest.mark.asyncio
@pytest.mark.parametrize("silent_ones", [SLACK[1:2], SLACK[1:4]], ids=["one", "three in a row"])
async def test_a_silent_copy_costs_its_own_chat_the_merge_and_nothing_else(
    slack, silent, monkeypatch, silent_ones
):
    """The merge holds the lock every write to the chat waits for, the restore's own too."""
    # A search the first start leaves running can hold a copy open when the second deletes it.
    no_search_after_the_restore(monkeypatch)
    silent.add_files(*(f"dashboard_{key}.jsonl" for key in silent_ones))
    state = await _start_after_the_merge(slack)
    # As after a merge that failed: the chat is there and the copy stays for the next start.
    assert set(SLACK) <= set(state._slots)
    assert _with_the_turn_of_the_copy(state) == [key for key in SLACK if key not in silent_ones]
    await silent.all_read()
    state = await _start_after_the_merge(slack)
    assert _with_the_turn_of_the_copy(state) == SLACK
    assert not list((slack / "sessions").glob("dashboard_slack_*.jsonl"))


@pytest.mark.asyncio
@pytest.mark.parametrize("prefix", ["", "dashboard_"], ids=["the chat's file", "the copy"])
async def test_a_file_that_answers_late_is_merged(slack, silent, prefix):
    """As long as the restore waits for the file of a chat that has no copy."""
    silent.add_files(f"{prefix}{SLACK[1]}.jsonl", takes=8.0)
    state = await _start_after_the_merge(slack)
    assert _with_the_turn_of_the_copy(state) == SLACK
    assert not (state.unrestored_slot_notice or {}).get("keys")


@pytest.mark.asyncio
async def test_a_copy_that_stops_half_way_costs_its_chat_the_merge_and_not_the_lock(
    slack, silent, monkeypatch
):
    """The chat is read, and later written, under the lock the merge would wait in."""
    no_search_after_the_restore(monkeypatch)
    silent.stops_half_way(f"dashboard_{SLACK[1]}.jsonl")
    state = await _start_after_the_merge(slack)
    assert set(SLACK) <= set(state._slots)
    assert _with_the_turn_of_the_copy(state) == [key for key in SLACK if key != SLACK[1]]
    assert silent.now == pytest.approx(history_patience.READ_LIMIT_S)
    state.conversation_log.append(SLACK[1], "user", "one more")


@pytest.mark.asyncio
@pytest.mark.parametrize("answers", [True, False])
async def test_only_the_chat_of_a_silent_copy_waits_for_it(slack, silent, monkeypatch, answers):
    monkeypatch.setattr(late_merges, "OTHERS_WAIT_S", 0)  # flake-ok: no merge ends before *until*
    silent.add_files(*(f"dashboard_{key}.jsonl" for key in SLACK[1:4]))
    silent.until = history_patience.OTHERS_WAIT_S
    state = next_start(slack)
    state.crewmate_prune_settled.set()
    task = asyncio.create_task(
        restore(state, passes=lambda: srv._converge_channel_transcripts(state))
    )
    healthy = {A, B, C, SLACK[0], SLACK[4]}
    await async_wait_until(lambda: task.done() or set(state._slots) == healthy)
    assert not task.done(), task
    if answers:
        silent.answer()
    else:
        silent.until = history_patience.ANSWER_LIMIT_S
    await await_until(task, what="the restore")
    assert silent.now <= silent.until
    assert set(state._slots) == healthy | set(SLACK)
    assert _with_the_turn_of_the_copy(state) == (SLACK if answers else [SLACK[0], SLACK[4]])


@pytest.mark.asyncio
async def test_the_pass_waits_once_however_many_copies_are_silent(slack, silent, monkeypatch):
    """The start gives a pass up after a while. A copy it has not come to by then would be merged
    after its chat was built without it."""
    monkeypatch.setattr(late_merges, "OTHERS_WAIT_S", 0)  # flake-ok: no merge ends before *until*
    silent.add_files(*(f"dashboard_{key}.jsonl" for key in SLACK))
    silent.until = history_patience.OTHERS_WAIT_S
    state = next_start(slack)
    state.crewmate_prune_settled.set()
    pass_ = asyncio.create_task(srv._converge_channel_transcripts(state))
    await await_until(pass_, what="the pass")
    assert all(late_merges.into(state, key.replace("_", ":", 1)) for key in SLACK)
    silent.answer()
    await async_wait_until(lambda: not late_merges.under_way(state))
    assert not list((slack / "sessions").glob("dashboard_slack_*.jsonl"))


@pytest.mark.asyncio
async def test_a_merge_stuck_in_its_write_holds_its_own_chat_alone(slack, monkeypatch):
    """Its file has answered, so the time it takes is none a read is given up after."""
    monkeypatch.setattr(late_merges, "OTHERS_WAIT_S", 0)  # flake-ok: the write ends with *go*
    go = threading.Event()
    real = channel_transcript_migration._write_merged

    def _write(path, *args):
        if path.stem == SLACK[0]:
            go.wait()
        return real(path, *args)

    monkeypatch.setattr(channel_transcript_migration, "_write_merged", _write)
    state = next_start(slack)
    state.crewmate_prune_settled.set()
    task = asyncio.create_task(
        restore(state, passes=lambda: srv._converge_channel_transcripts(state))
    )
    try:
        others = {A, B, C, *SLACK[1:]}
        await async_wait_until(lambda: task.done() or set(state._slots) == others)
        assert not task.done(), task
        assert _with_the_turn_of_the_copy(state) == SLACK[1:]
    finally:
        go.set()
    await await_until(task, what="the restore")
    assert _with_the_turn_of_the_copy(state) == SLACK


@pytest.mark.asyncio
async def test_late_merges_take_turns(home, monkeypatch):
    """All at once, they would use up each other's time and leave healthy copies unmerged."""
    running: set[str] = set()
    at_once: list[int] = []

    async def _merge(copy, *, remove):
        running.add(copy.stem)
        at_once.append(len(running))
        await asyncio.sleep(0)
        running.discard(copy.stem)
        return remove

    monkeypatch.setattr(late_merges, "_merge", _merge)
    state = next_start(home)
    copies = [
        channel_transcript_migration.LeftoverCopy(f"slack_{at}", f"dashboard_slack_{at}", False)
        for at in range(3 * late_merges._AT_ONCE)
    ]
    late_merges.begin(state, copies, remove=True)
    await async_wait_until(lambda: not late_merges.under_way(state))
    assert (len(at_once), max(at_once)) == (len(copies), late_merges._AT_ONCE)


@pytest.mark.asyncio
async def test_two_copies_of_one_chat_go_in_by_their_names(slack, silent):
    """The chat keeps the folder of the first. Which file answers first decides nothing."""
    key = SLACK[1]
    first, second = f"dashboard_dashboard_{key}", f"dashboard_{key}"
    _write_rows(slack, first, ("from the second copy", 12), folder_id="first")
    _write_rows(slack, second, ("from the tab", 11), folder_id="second")
    silent.add_files(f"{first}.jsonl", takes=8.0)
    state = await _start_after_the_merge(slack)
    assert state.conversation_log.get_metadata(key)["folder_id"] == "first"


@pytest.mark.asyncio
async def test_the_chat_of_two_late_copies_waits_for_both(slack, silent, monkeypatch):
    """A name can carry the prefix of a copy twice."""
    monkeypatch.setattr(late_merges, "OTHERS_WAIT_S", 0)  # flake-ok: one merge outlasts *until*
    key = SLACK[1]
    soon, later = f"dashboard_dashboard_{key}", f"dashboard_{key}"
    _write_rows(slack, soon, ("from the second copy", 12))
    silent.add_files(f"{soon}.jsonl", takes=8.0)
    silent.add_files(f"{later}.jsonl", takes=12.0)
    silent.until = 11.0
    state = next_start(slack)
    state.crewmate_prune_settled.set()
    task = asyncio.create_task(
        restore(state, passes=lambda: srv._converge_channel_transcripts(state))
    )
    await async_wait_until(lambda: task.done() or len(late_merges.under_way(state)) == 1)
    assert not task.done(), task
    assert not (slack / "sessions" / f"{soon}.jsonl").exists()
    assert key not in state._slots
    silent.until = math.inf
    await await_until(task, what="the restore")
    built = [message["content"] for message in state._slots[key].messages]
    assert built == ["from slack", "from the tab", "from the second copy"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "key, stem, line",
    [
        (SLACK[1], SLACK[1], {"tab_id": "tab-9"}),
        (SLACK[1], SLACK[1], {}),
        ("cron-0a1b2c3d", "cron_0a1b2c3d", {}),
    ],
    ids=["", "no tab id yet", "no tab id yet, on screen"],
)
async def test_a_merge_stuck_in_its_write_ends_with_its_limit(
    slack, monkeypatch, caplog, key, stem, line
):
    """The mount goes away under the locks. Its chat comes back without the turn of the copy, as
    after a merge that failed, and what the write leaves is whole. A first tab id is written
    behind the same lock, and neither the restore nor the other chats wait for it for good."""
    # The merge is let go only after the restore ends, which is when the search of every
    # transcript starts. That search can hold the copy open while the merge deletes it, and
    # Windows refuses the delete, so the copy would stay for a reason this test is not about.
    no_search_after_the_restore(monkeypatch)
    link = stem.replace("_", ":", 1)
    _write_rows(slack, stem, ("from slack", 10), linked_session_key=link, **line)
    on_screen = key != stem
    if on_screen:  # a cron chat is built before the passes, which a channel's chat waits for
        rows = ("from slack", 10), ("from the tab", 11)
        _write_rows(slack, f"dashboard_{stem}", *rows, closed=True)
        registry = {"keys": [A, B, C, *SLACK, key], "ts": 0.0, "focus": key}
        (slack / "open_slots.json").write_text(json.dumps(registry), encoding="utf-8")
    # The write and its lock end only with *go*, so any limit is over before them.
    monkeypatch.setattr(late_merges, "READ_LIMIT_S", 0.5)  # flake-ok: write never ends
    monkeypatch.setattr(history, "_FLOCK_ACQUIRE_TIMEOUT_S", 0.5)  # flake-ok: nor does its lock
    go, begun, over = threading.Event(), threading.Event(), threading.Event()
    stuck = threading.Event()
    real_write = channel_transcript_migration._write_merged
    real_merge = late_merges.merge_copy

    def _merge(*args, **kwargs):
        begun.set()
        try:
            return real_merge(*args, **kwargs)
        finally:
            over.set()

    def _write(*args):
        stuck.set()
        go.wait()
        return real_write(*args)

    monkeypatch.setattr(channel_transcript_migration, "_write_merged", _write)
    monkeypatch.setattr(late_merges, "merge_copy", _merge)
    copy = channel_transcript_migration.LeftoverCopy(stem, f"dashboard_{stem}", on_screen)
    state = next_start(slack)
    boot_tabs.kick(state)

    async def _passes() -> None:
        assert (key in state._slots) == on_screen
        monkeypatch.setattr(history_patience, "OTHERS_WAIT_S", 0.5)  # flake-ok: write never ends
        late_merges.begin(state, [copy], remove=True)
        await async_wait_until(lambda: stuck.is_set() or not late_merges.under_way(state))
        if on_screen:  # the other chats, all still to come, do not wait for as long as that
            monkeypatch.setattr(late_merges, "READ_LIMIT_S", math.inf)  # flake-ok: no limit at all

    try:
        await await_until(asyncio.create_task(restore(state, passes=_passes)), what="the restore")
        assert owed_tabs.over(state)
        assert {A, B, C, *SLACK, key} == set(state._slots)
        assert [message["content"] for message in state._slots[key].messages] == ["from slack"]
        assert f"without merging dashboard_{stem} into {stem}" in caplog.text
    finally:
        go.set()
    await async_wait_until(lambda: over.is_set() or not begun.is_set())
    await async_wait_until(lambda: state.conversation_log.get_metadata(stem).get("tab_id"))
    rows = [row["content"] for row in state.conversation_log.read_messages(stem)]
    copy_stays = (slack / "sessions" / f"dashboard_{stem}.jsonl").exists()
    assert (rows, copy_stays) in ((["from slack"], True), (["from slack", "from the tab"], False))


@pytest.mark.asyncio
@pytest.mark.parametrize("filed", [False, True], ids=["closed", "filed"])
async def test_the_restore_ends_after_a_late_merge_whose_chat_is_not_open(
    slack, monkeypatch, filed
):
    """What starts then reads the channels' transcripts. The page has its list before. A filed
    copy is no chat of its own: built from it, one would miss what was said in the channel."""
    key = SLACK[1]
    (take_out_of_the_registry if filed else close_tab)(slack, key)
    state = next_start(slack)
    log = state.conversation_log
    if filed:
        await asyncio.to_thread(log.update_metadata, f"dashboard:{key}", {"folder_id": "f1"})
    go = threading.Event()
    real = late_merges.merge_copy
    monkeypatch.setattr(
        late_merges, "merge_copy", lambda *args, **kwargs: (go.wait(), real(*args, **kwargs))[1]
    )
    lists: list[set[str]] = []
    monkeypatch.setattr(state, "_do_slots_broadcast", lambda: lists.append(set(state._slots)))
    copy = channel_transcript_migration.LeftoverCopy(key, f"dashboard_{key}", False)

    async def _passes() -> None:
        late_merges.begin(state, [copy], remove=True)

    task = asyncio.create_task(restore(state, passes=_passes))
    try:
        everyone = {A, B, C, *SLACK} - {key}
        await async_wait_until(
            lambda: task.done() or any(everyone <= sent for sent in lists), describe=lambda: lists
        )
        assert not task.done() and not owed_tabs.over(state)
        assert key not in state._slots
    finally:
        go.set()
    await await_until(task, what="the restore")
    assert key not in state._slots
    assert [row["content"] for row in log.read_messages(key)] == ["from slack", "from the tab"]


@pytest.mark.asyncio
async def test_the_log_names_the_silent_file_and_not_its_healthy_copy(slack, silent, caplog):
    silent.add_files(f"{SLACK[1]}.jsonl")
    state = await _start_after_the_merge(slack)
    assert state.unrestored_slot_notice["keys"] == [SLACK[1]]
    assert _with_the_turn_of_the_copy(state) == [key for key in SLACK if key != SLACK[1]]
    assert f"Session file {SLACK[1]} gives no answer" in caplog.text
    assert f"Session file dashboard_{SLACK[1]} gives no answer" not in caplog.text


# ── What is no transcript ──


@pytest.mark.asyncio
async def test_a_pass_that_never_ends_does_not_hold_the_chats(home, monkeypatch, caplog):
    monkeypatch.setattr(tab_restore, "PASS_LIMIT_S", 0)  # flake-ok: the pass never ends
    state = next_start(home)
    never = asyncio.Event()

    async def _passes() -> None:
        await tab_restore.run_pass(state, "a pass that hangs", never.wait())

    await restore(state, passes=_passes)
    assert set(state._slots) == {A, B, C}
    assert "a pass that hangs" in caplog.text
    never.set()


@pytest.mark.asyncio
async def test_a_pass_that_fails_is_the_starts_failure(home):
    state = next_start(home)

    async def _fails() -> None:
        raise LookupError("broken")

    with pytest.raises(LookupError):
        await tab_restore.run_pass(state, "a pass", _fails())


def test_a_session_log_that_never_answers_leaves_the_creator_unknown(home, monkeypatch, caplog):
    go = threading.Event()
    folds: list[dict] = []

    def _fold(meta) -> None:
        folds.append(meta)
        go.wait()

    monkeypatch.setattr(chat_persistence, "_seed_session_tree", _fold)
    monkeypatch.setattr(restore_inputs, "FOLD_LIMIT_S", 0)  # flake-ok: the fold never ends
    reads = restore_inputs.RestoreReads()
    try:
        reads.session_tree({"created_by": A})
        assert "without their creator" in caplog.text
        # The next worker does not wait for it again.
        reads.session_tree({"created_by": A})
        assert len(folds) == 1
    finally:
        go.set()


def test_a_chat_with_no_creator_folds_nothing(monkeypatch):
    monkeypatch.setattr(chat_persistence, "_seed_session_tree", lambda _meta: pytest.fail("folded"))
    restore_inputs.RestoreReads().session_tree({})
