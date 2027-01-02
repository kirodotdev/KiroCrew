"""Whatever order a chat's rows, tool results and saves come in, the file reads back as memory.

A slow tool's result is saved on a later row of the chat (``dashboard/late_results.py``)
and every reader puts it back on the tool row. Here random sequences of the things that
happen to a chat (rows, calls that end in any order, output so far, an edit, a rewind, a
full window, a rotation, a restart) are saved by the real periodic flush and the real
save. After each save the whole chat, archive included, must read back as the rows in
memory: every row once and in order, every result once and on its own row.
"""

from __future__ import annotations

import json
import os
import random
from pathlib import Path
from typing import Any

import pytest
from test_transcript_file_change_bound import KEY, _make_state, _write

from kiro_crew import history as history_module
from kiro_crew import history_late_results, history_rewrite
from kiro_crew.dashboard import chat_persistence, late_results
from kiro_crew.dashboard.chat_persistence import _rehydrate_slot_from_history, _save_slot_to_history
from kiro_crew.dashboard.slot_persistence.message_entries import _build_message_entry_uncached
from kiro_crew.history_archive_text import rotated_segment_paths
from kiro_crew.testing.clock import ManualClock

NAME = KEY.removeprefix("dashboard_")
WINDOW = 16
LOADED = 10
STEPS = 140
#: How long a change of a big chat may stay out of its file while the turn runs.
LONGEST = late_results._LONGEST_WAIT_SECS - late_results._FLUSH_SLACK_SECS


class _Chat:
    """One chat, the rows it should hold, and what its saves may still leave out."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int) -> None:
        self.dice = random.Random(seed)
        self.clock = ManualClock(monotonic_start=0.0)
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        monkeypatch.setattr("kiro_crew.dashboard.state._MAX_SLOT_MESSAGES", WINDOW)
        # A restart loads less than a full window, as with the real numbers.
        monkeypatch.setattr(chat_persistence, "_WINDOW_ROWS", LOADED)
        self.clock.install(monkeypatch, late_results)
        # A file this small counts as a big one, so a result does wait for a row.
        monkeypatch.setattr(late_results, "_LONGEST_WAIT_BYTES", 1000)
        monkeypatch.setattr(history_module, "_SESSION_MAX_BYTES", self.dice.choice((2_500, 10**8)))
        monkeypatch.setattr(history_module, "_SESSION_KEEP_LINES", 4)
        self.whole = 0
        real = chat_persistence.atomic_write

        def count(*args: Any, **kwargs: Any) -> Any:
            self.whole += 1
            return real(*args, **kwargs)

        monkeypatch.setattr(chat_persistence, "atomic_write", count)
        tmp_path.mkdir(parents=True, exist_ok=True)
        first = {"role": "user", "content": "start", "ts": "2026-10-11T09:00:00"}
        source = {"source_thread": "dashboard", "source_user": "dashboard"}
        self.path = _write(tmp_path, [{**first, **source, "meta": {"mid": "m-first"}}])
        self.state = _make_state(tmp_path)
        self.said = self.unsaved = 0
        self.rows: list[dict] = []
        #: The rows the file is behind on, each with the time since when.
        self.behind: dict[str, float] = {}
        #: The archive files already looked at; a later edit leaves them as they are.
        self.archives: set[Path] = set()
        self.reopen()

    # -- what happens to a chat --------------------------------------------------------

    def reopen(self) -> None:
        self.state._slots.pop(NAME, None)
        slot = _rehydrate_slot_from_history(self.state, NAME)
        assert slot is not None
        self.state._slots[NAME] = self.slot = slot
        rows = self.read()
        self.rows = rows[: len(rows) - len(slot.messages)] + list(slot.messages)

    def _add(self, role: str, text: str, meta: dict | None = None) -> None:
        self.said += 1
        self.unsaved += 1
        if self.unsaved > WINDOW - LOADED:  # a real window never fills between two flushes
            self.flush()
        row = self.slot.append(role, f"{text} {self.said}", "", meta=meta or {})
        self.rows.append(row)

    def say(self) -> None:
        self._add(self.dice.choice(("user", "assistant")), "words")

    def say_held(self) -> None:
        """A reply cut at a tool call, saved without its last word."""
        self._add("assistant", "" if self.dice.random() < 0.3 else "words of")
        self.rows[-1]["content"] = self.rows[-1]["content"].rstrip("0123456789").lstrip()

    def give_back(self) -> None:
        held = [m for m in self.slot.messages[-6:] if history_late_results.may_grow(m)]
        if held:
            self.said += 1
            # A word that ends in a space may be followed by one more.
            held[-1]["content"] += f"word{self.said}" + self.dice.choice(("", " "))
            self.slot._dirty = True

    def call(self) -> None:
        self.slot._turn_admission_reserved = True
        self._add("tool", "Tool: run", {"tool_call_id": f"c-{self.said}"})

    def _open(self) -> list[dict]:
        tools = [m for m in self.slot.messages if m["role"] == "tool"]
        return [m for m in tools if not m["meta"].get("done")]

    def _more(self, meta: dict, text: str) -> str:
        """Output that mostly grows, as a shell's does, and now and then is other text."""
        before = meta.get("output", "") if self.dice.random() < 0.8 else ""
        return f"{before}{text} {self.said}\n"

    def progress(self) -> None:
        if rows := self._open():
            self.said += 1
            meta = self.dice.choice(rows)["meta"]
            meta["output"] = self._more(meta, "so far")
            self.slot._dirty = True

    def status(self) -> None:
        if rows := self._open():
            row = self.dice.choice(rows)
            row["meta"]["crew_tool"] = {"kind": "execute", "status": "pending"}
            self.said += 1
            row["meta"]["input"] = row["meta"].get("input", "") + f"arg {self.said} "
            title = row["content"] if self.dice.random() < 0.5 else "Tool: ran"
            row["content"] = f"{title} {self.said}"
            self.slot._dirty = True

    def end(self) -> None:
        if rows := self._open():
            self.said += 1
            meta = self.dice.choice(rows)["meta"]
            meta["output"] = self._more(meta, "out")
            meta["crew_tool"] = {"kind": "execute", "status": "completed"}
            meta["done"] = True
            self.slot._dirty = True

    def edit(self) -> None:
        self.said += 1
        row = self.dice.choice(self.slot.messages)
        if self.dice.random() < 0.5 and row["role"] == "tool" and "output" in row["meta"]:
            row["meta"]["output"] = f"withheld {self.said}"
        else:
            row["content"] = f"edited {self.said}"
        self.slot._dirty = True
        # Saved at once: a row that leaves the window with an unsaved edit loses the edit.
        self.flush()

    def rewind(self) -> None:
        keep = self.dice.randint(1, len(self.slot.messages))
        cut = len(self.slot.messages) - keep
        self.slot.messages[:] = self.slot.messages[:keep]
        del self.rows[len(self.rows) - cut :]
        self.slot._disk_window_len = min(self.slot._disk_window_len, keep)
        self.slot._pending_rewrite = self.slot._dirty = True
        self.save()

    # -- saves -------------------------------------------------------------------------

    def flush(self) -> None:
        self.clock.advance(5)
        self.state._flush_dirty_slots()
        self.check(waiting=self.slot.running)

    def save(self) -> None:
        assert _save_slot_to_history(self.state, self.slot) is True
        self.check(waiting=False)

    def end_turn(self) -> None:
        """The turn ends and memory reads the chat: only read rows are ever rotated out."""
        self.slot._turn_admission_reserved = False
        self.flush()
        log = self.state.conversation_log
        log.mark_consolidated(KEY, len(log.read_messages(KEY)), log.rotation_generation(KEY))
        self.slot._dirty = True
        self.flush()

    def restart(self) -> None:
        self.slot._turn_admission_reserved = False
        self.save()
        self.reopen()
        self.check(waiting=False)

    # -- what must hold ----------------------------------------------------------------

    def read(self) -> list[dict]:
        log = self.state.conversation_log
        log._invalidate_cache(KEY)
        return log.read_messages_chained_full(KEY)

    def check(self, *, waiting: bool) -> None:
        self.unsaved = 0
        got = [_plain(row) for row in self.read()]
        want = [_plain(_build_message_entry_uncached(row)) for row in self.rows]
        assert [r["meta"]["mid"] for r in got] == [r["meta"]["mid"] for r in want]
        behind = [i for i, (g, w) in enumerate(zip(got, want, strict=True)) if g != w]
        since, self.behind = self.behind, {}
        for i in behind:
            row = want[i]
            mid = row["meta"]["mid"]
            assert row["role"] in ("tool", "assistant"), (got[i], row)
            assert waiting, (got[i], row)
            assert self.slot._dirty, "a result is owed and nothing says so"
            self.behind[mid] = since.get(mid, self.clock.monotonic())
            assert self.clock.monotonic() - self.behind[mid] < LONGEST, (got[i], row)
            assert not got[i]["meta"].get("done")
        self.check_archive()

    def check_archive(self) -> None:
        """A row goes to the archive as a save of the whole chat writes it."""
        entries = [_build_message_entry_uncached(row) for row in self.rows]
        whole = {entry["meta"]["mid"]: json.loads(json.dumps(entry)) for entry in entries}
        for path in rotated_segment_paths(self.path.parent, KEY):
            if path in self.archives:
                continue
            self.archives.add(path)
            header, *lines = path.read_text().splitlines(keepends=True)
            assert not any(history_late_results.carried(json.loads(line)) for line in lines)
            if json.loads(header)["reason"] == "rotate":  # else rows a rewind took away
                rows = [history_late_results.without_own_record(json.loads(ln)) for ln in lines]
                assert rows == [whole[row["meta"]["mid"]] for row in rows]


def _plain(row: dict) -> dict:
    return {**row, "meta": history_late_results.without_carried(row.get("meta") or {})}


_ACTIONS = (
    ("say", 5),
    ("say_held", 2),
    ("give_back", 3),
    ("call", 6),
    ("end", 7),
    ("progress", 2),
    ("status", 2),
    ("flush", 9),
    ("save", 1),
    ("edit", 1),
    ("rewind", 1),
    ("end_turn", 1),
    ("restart", 1),
)


#: More for a run by hand: ``LATE_RESULTS_SEEDS=100:400``.
_FIRST, _LAST = map(int, os.environ.get("LATE_RESULTS_SEEDS", "0:40").split(":"))


@pytest.mark.parametrize("seed", range(_FIRST, _LAST))
def test_the_file_reads_back_as_memory(tmp_path, monkeypatch, seed) -> None:
    chat = _Chat(tmp_path, monkeypatch, seed)
    names, weights = zip(*_ACTIONS)
    done: list[str] = []
    for _step in range(STEPS):
        done.append(chat.dice.choices(names, weights)[0])
        try:
            getattr(chat, done[-1])()
        except AssertionError as exc:
            raise AssertionError(f"after {done}: {exc}") from exc
    chat.restart()


def test_the_random_chats_do_rotate_with_results_on_later_rows(tmp_path, monkeypatch) -> None:
    """Control: some of the sequences above rotate a file that holds results on later rows."""
    moved = 0
    settled = history_rewrite.settled

    def count(lines: list[str]) -> list[str]:
        nonlocal moved
        out = settled(lines)
        moved += out is not lines
        return out

    for seed in range(12):
        with monkeypatch.context() as patch:
            patch.setattr(history_rewrite, "settled", count)
            chat = _Chat(tmp_path / str(seed), patch, seed)
            names, weights = zip(*_ACTIONS)
            for _step in range(STEPS):
                getattr(chat, chat.dice.choices(names, weights)[0])()
    assert moved


def test_the_random_chats_do_put_results_on_later_rows(tmp_path, monkeypatch) -> None:
    """Control: the sequences above reach the save they are about."""
    carried = 0
    for seed in range(4):
        with monkeypatch.context() as patch:
            chat = _Chat(tmp_path / str(seed), patch, seed)
            for _ in range(12):
                chat.call()
                chat.flush()
                chat.end()
                chat.say()
                before = chat.whole
                chat.flush()
                assert chat.whole == before or chat.slot._disk_older_rotated_rows
            text = chat.path.read_text()
            carried += sum(
                bool(history_late_results.carried(json.loads(ln))) for ln in text.splitlines()
            )
    assert carried
