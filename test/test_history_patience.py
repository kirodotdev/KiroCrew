"""A transcript that never answers costs one thread, and a pass over the others ends."""

from __future__ import annotations

import builtins
import os
import threading
from types import SimpleNamespace

import pytest

from kiro_crew import history_patience
from kiro_crew.history import ConversationLog
from kiro_crew.history_patience import (
    FolderNotAnswering,
    NoAnswer,
    asked,
    read_each,
    until_answered,
)
from kiro_crew.testing.wait import wait_until


@pytest.fixture
def silent(monkeypatch):
    """Items and files that do not answer until ``answer()``, on a clock only they move."""

    class _Silent:
        def __init__(self) -> None:
            self.names: set[str] = set()
            self.now = 0.0
            self.waiting = threading.Event()
            self._go = threading.Event()

        def hold(self, name: object) -> None:
            if str(name) in self.names and not self._go.is_set():
                self.waiting.set()
                self._go.wait()

        def answer(self) -> None:
            self._go.set()

        def wait(self, ended: threading.Event, _seconds: float) -> None:
            wait_until(lambda: ended.is_set() or self.waiting.is_set())
            if self.waiting.is_set() and not ended.is_set():
                self.waiting.clear()
                self.now += history_patience.SILENT_AFTER_S

    found = _Silent()
    monkeypatch.setattr(history_patience, "time", SimpleNamespace(monotonic=lambda: found.now))
    monkeypatch.setattr(history_patience, "_wait", found.wait)
    yield found
    found.answer()


def _reader(silent, seen: list[str] | None = None):
    def _read(item: str) -> str:
        silent.hold(item)
        if seen is not None:
            seen.append(item)
        return item.upper()

    return _read


def test_a_pass_goes_on_without_a_silent_item_and_keeps_the_order(silent):
    silent.names = {"b"}
    assert read_each(_reader(silent), ["a", "b", "c", "d"]) == [("a", "A"), ("c", "C"), ("d", "D")]
    assert not history_patience._passes


def test_a_late_answer_is_told_and_changes_no_result(silent):
    silent.names = {"b"}
    late = threading.Event()
    got = read_each(_reader(silent), ["a", "b", "c"], late=late.set)
    assert not late.is_set()
    silent.answer()
    wait_until(late.is_set)
    assert [item for item, _ in got] == ["a", "c"]


def test_silent_items_in_a_row_are_the_folder(silent):
    silent.names = {"a", "b", "c"}
    read: list[str] = []
    with pytest.raises(FolderNotAnswering):
        read_each(_reader(silent, read), ["a", "b", "c", "d"])
    assert read == []


def test_silent_items_with_answers_in_between_are_not(silent):
    silent.names = {"a", "c", "e", "g"}
    got = read_each(_reader(silent), list("abcdefgh"))
    assert [item for item, _ in got] == ["b", "d", "f", "h"]


def test_what_a_read_raises_ends_the_pass_and_is_raised(silent):
    seen: list[str] = []

    def _read(item: str) -> None:
        seen.append(item)
        if item == "b":
            raise LookupError(item)

    with pytest.raises(LookupError):
        read_each(_read, ["a", "b", "c"])
    assert seen == ["a", "b"]


def test_a_pass_waits_longer_for_a_file_that_has_answered(tmp_path, silent, monkeypatch):
    path = tmp_path / "long.jsonl"
    path.write_text("first\nmore\n")

    def _read(item: str) -> str:
        with asked(path) as ask, open(path, "rb") as handle:
            handle.readline()
            ask.heard_from(handle)
            silent.hold(item)
        return item

    def _one_wait(ended: threading.Event, seconds: float) -> None:
        silent.wait(ended, seconds)
        silent.answer()

    silent.names = {"long"}
    monkeypatch.setattr(history_patience, "_wait", _one_wait)
    assert read_each(_read, ["long"]) == [("long", "long")]
    assert silent.now >= history_patience.SILENT_AFTER_S


def test_a_silent_file_after_a_slow_one_gets_its_own_limit(tmp_path, silent, monkeypatch):
    waits: list[float] = []

    def _one_wait(ended: threading.Event, seconds: float) -> None:
        waits.append(seconds)
        silent.wait(ended, seconds)

    monkeypatch.setattr(history_patience, "_wait", _one_wait)
    path = tmp_path / "long.jsonl"
    path.write_text("first\nmore\n")

    def _read(item: str) -> str:
        with asked(path) as ask, open(path, "rb") as handle:
            ask.heard_from(handle)
            silent.waiting.set()
            wait_until(lambda: len(waits) > 1)
        return item

    assert read_each(_read, ["long"]) == [("long", "long")]
    assert max(waits) <= history_patience.SILENT_AFTER_S


def test_the_files_of_one_chat_get_their_whole_time_in_one_wait(monkeypatch):
    waits: list[float] = []

    def _one_wait(ended: threading.Event, seconds: float) -> None:
        waits.append(seconds)
        wait_until(ended.is_set)

    def _read(item: str) -> str:
        wait_until(lambda: waits)
        return item.upper()

    monkeypatch.setattr(history_patience, "time", SimpleNamespace(monotonic=lambda: 0.0))
    monkeypatch.setattr(history_patience, "_wait", _one_wait)
    assert read_each(_read, ["a", "b"], patient=True) == [("a", "A"), ("b", "B")]
    assert waits == [history_patience.ANSWER_LIMIT_S]


def test_a_host_with_no_thread_left_reads_on_the_callers(silent, monkeypatch):
    class _Refused(threading.Thread):
        def start(self) -> None:
            raise RuntimeError("can't start new thread")

    without = SimpleNamespace(**{**vars(threading), "Thread": _Refused})
    monkeypatch.setattr(history_patience, "threading", without)
    where: list[int] = []
    read_each(lambda _item: where.append(threading.get_ident()), ["a", "b"])
    assert where == [threading.get_ident()] * 2


def test_a_second_read_of_a_silent_file_is_refused_until_it_answers(silent):
    silent.names = {"f"}
    done = threading.Event()

    def _first() -> None:
        with asked("f"):
            silent.hold("f")
        done.set()

    threading.Thread(target=_first, daemon=True).start()
    wait_until(silent.waiting.is_set)
    # Somebody else waits for it, and not for long: this read may wait beside it.
    with asked("f"):
        pass
    silent.now += history_patience.SILENT_AFTER_S
    with pytest.raises(NoAnswer) as refused, asked("f"):
        raise AssertionError("not reached")
    assert refused.value.path == "f"
    with asked("another"):
        pass
    silent.answer()
    wait_until(done.is_set)
    with asked("f"):
        pass


def test_a_reader_with_a_longer_limit_waits_until_the_file_was_asked_that_long(silent, monkeypatch):
    assert until_answered("f")
    silent.names = {"f"}

    def _first() -> None:
        with asked("f"):
            silent.hold("f")

    threading.Thread(target=_first, daemon=True).start()
    wait_until(silent.waiting.is_set)
    silent.now = history_patience.SILENT_AFTER_S
    waits: list[float] = []
    monkeypatch.setattr(history_patience, "_wait", lambda _answered, seconds: waits.append(seconds))
    assert not until_answered("f")
    silent.now = 20.0
    assert not until_answered("f")
    assert waits == [history_patience.ANSWER_LIMIT_S - history_patience.SILENT_AFTER_S, 0.0]


def test_a_long_read_is_no_wait_for_an_answer(tmp_path, silent):
    path = tmp_path / "long.jsonl"
    path.write_text("one\ntwo\n", encoding="utf-8")
    with asked(path) as ask, open(path, encoding="utf-8") as handle:
        ask.heard_from(handle)
        silent.now += history_patience.SILENT_AFTER_S
        with asked(path):
            pass
        assert handle.read() == "one\ntwo\n"


# ── The two indexes that hold a lock while they read every transcript ──


@pytest.fixture
def home(tmp_path, silent, monkeypatch):
    log = ConversationLog(base_dir=tmp_path)
    for at in range(4):
        log.append(f"dashboard:chat-{at}", "user", f"hello {at}", tab_id=f"tab{at % 2}")
    real = builtins.open

    def _open(file, *args, **kwargs):
        if isinstance(file, (str, os.PathLike)):
            silent.hold(os.path.basename(file))
        return real(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", _open)
    return ConversationLog(base_dir=tmp_path)


def test_the_tab_index_does_not_wait_for_a_silent_file(home, silent):
    silent.names = {"dashboard_chat-3.jsonl"}
    assert home.chained_keys("dashboard:chat-0") == ["dashboard:chat-0", "dashboard:chat-2"]
    assert home.chained_keys("dashboard:chat-1") == ["dashboard:chat-1"]
    # Its answer puts it where it belongs.
    silent.answer()
    wait_until(lambda: home._tab_id_index is None)
    assert home.chained_keys("dashboard:chat-1") == ["dashboard:chat-1", "dashboard:chat-3"]


def test_a_chat_is_not_read_from_an_index_that_was_built_without_it(home, silent):
    silent.names = {"dashboard_chat-3.jsonl"}
    assert home.chained_keys("dashboard:chat-1") == ["dashboard:chat-1"]
    # The file has answered, and the reader that drops the index has not come to it.
    with home._lock:
        silent.answer()
        assert history_patience.until_answered(home._path("dashboard:chat-3"))
        assert home.chained_keys("dashboard:chat-3") == ["dashboard:chat-1", "dashboard:chat-3"]


def test_a_chain_known_to_hold_a_silent_file_is_not_read_without_it(home, silent, tmp_path):
    home.list_sessions_indexed()
    assert home._listing_index.save()
    again = ConversationLog(base_dir=tmp_path)
    silent.names = {"dashboard_chat-3.jsonl"}
    # The last run's heads say that chat-3 is a part of this chat.
    with pytest.raises(NoAnswer):
        again.read_messages_chained("dashboard:chat-1")
    assert len(again.read_messages_chained("dashboard:chat-0")) == 2


def test_a_listing_does_not_wait_for_a_silent_file(home, silent):
    silent.names = {"dashboard_chat-1.jsonl"}
    rows, complete = home.list_sessions_status()
    assert {row["key"] for row in rows} == {f"dashboard_chat-{at}" for at in (0, 2, 3)}
    assert complete is False
    # Asked again at once, it is refused and not waited for.
    assert len(home.list_sessions_indexed()) == 3
    silent.answer()
    wait_until(lambda: len(home.list_sessions_indexed()) == 4)


def test_the_direct_scan_does_not_wait_for_a_silent_file(home, silent):
    silent.names = {"dashboard_chat-1.jsonl"}
    rows, complete = home._catalog_projection.list_sessions_status()
    assert (len(rows), complete) == (3, False)


def test_a_folder_that_answers_for_none_of_its_files_lists_nothing(home, silent):
    silent.names = {f"dashboard_chat-{at}.jsonl" for at in range(4)}
    assert home.list_sessions_status() == ([], False)
    assert home.listing_identities() is None
