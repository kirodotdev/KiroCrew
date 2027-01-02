"""The stored row count of a transcript survives the rewrites that change no row.

A count of a long chat reads and parses every row while it holds the interpreter
lock. A rename, a tag or the marker of a memory pass replaces the file and leaves
every row as it is, so the count that held for the old file holds for the new one.

The rule every test here checks: a stored count, if there is one, equals a full
count of the file as it is.
"""

from __future__ import annotations

import json
import random
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from test_slot_save_append_tail import _primed, _row
from transcript_ops_helpers import KEY, Chat

from kiro_crew import history, history_state_line, transcript_count
from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
from kiro_crew.transcript_count import count_messages, stored_count

#: Text that JSON, ``splitlines`` or UTF-8 treats in a special way.
_TEXTS = (
    "plain words",
    "",
    "内存 and 😀",
    "line\nbreak and a separator \u2028 inside",
    '{"_type": "metadata", "after": "no state line"}',
    "x" * 3000,
)
#: First lines another program or a torn write can leave.
_DAMAGED_FIRST_LINES = (
    b"{not json\n",
    b"\n",
    b"\xff\xfe\n",
    # The metadata writers find no JSON here, and the full count finds a row.
    '\u00a0{"role": "user", "content": "behind a no-break space"}\n'.encode(),
    b'{"role": "user", "content": "a row on line 0"}\n',
    b'{"_type": "metadata", "created_at": "c"}\r{"role": "user", "content": "glued"}\n',
)


def _line(rng: random.Random) -> bytes:
    text = rng.choice(_TEXTS) * rng.randint(1, 2)
    row = {"role": rng.choice(["user", "assistant", "tool"]), "content": text}
    return json.dumps(row).encode() + b"\n"


class _Chat(Chat):
    """The shared transcript, and what else can happen to its first line and its rows."""

    def foreign(self, data: bytes) -> None:
        self._foreign(data, in_place=True)

    def damaged_row(self) -> None:
        row = self.rng.choice([b"{cut\n", b"\xff\xfe\n", b'{"role": "user", "content": "\xff"}\n'])
        self.foreign(self.path.read_bytes() + row)

    def damaged_first_line(self) -> None:
        rest = self.path.read_bytes().partition(b"\n")[2]
        self.foreign(self.rng.choice(_DAMAGED_FIRST_LINES) + rest)

    def state_line(self) -> None:
        """What a release that writes state lines appends, sometimes cut short."""
        data = self.path.read_bytes()
        head = data.partition(b"\n")[0]
        record = {
            "_type": "metadata",
            "after": history_state_line.digest(head),
            "state": {"closed": True, "closed_at": 5.0, "closed_id": "c1"},
        }
        line = json.dumps(record).encode() + b"\n"
        assert line.startswith(history_state_line.MARK)
        cut = self.rng.choice([len(line), len(line) - 1, 12])
        self.foreign(data + line[:cut])

    def sub_offset(self) -> None:
        offset = self.log.consolidated_offset(KEY)
        self.log.advance_consolidation_sub_offset(KEY, offset, 7, self.log.rotation_generation(KEY))

    def mark_prefs(self) -> None:
        end = self.rng.randint(0, 9)
        self.log.mark_prefs_consolidated(KEY, end, self.log.rotation_generation(KEY))

    def repair(self) -> None:
        from kiro_crew.history_rewrite import repair_undecodable

        log = self.log
        with log._locked(KEY):
            repair_undecodable(log, KEY)

    def count(self) -> None:
        assert self.log._count_messages(KEY) == count_messages(self.path)

    def operations(self) -> list[Callable[[], None]]:
        own = [self.append, self.rename, self.merge, self.mark, self.sub_offset, self.mark_prefs]
        own += [self.reopen, self.repair, self.compact, self.rotate]
        other = [self.foreign_append, self.damaged_row, self.damaged_first_line, self.state_line]
        # A count after most steps: a count nobody stored would prove nothing.
        return own * 2 + other + [self.count] * 20


#: What an operation may raise on a damaged file, as it does without a stored count.
_REFUSALS = (ValueError, AttributeError)


@pytest.mark.parametrize("seed", range(12))
def test_a_stored_count_equals_a_full_count_after_any_operation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    rng = random.Random(seed)
    chat = _Chat(tmp_path, rng, monkeypatch, _line)
    for step in range(80):
        operation = rng.choice(chat.operations())
        try:
            operation()
        except _REFUSALS:
            pass
        stored = stored_count(chat.path)
        assert stored in (None, count_messages(chat.path)), (seed, step, operation.__name__)


_HEADER_REWRITES: dict[str, Callable[[_Chat], Any]] = {
    "rename": lambda c: c.log.update_metadata(KEY, {"title": "a longer title"}),
    "merge": lambda c: c.log.update_metadata_if(KEY, {"agent": "another"}, lambda _m: True),
    "marker": lambda c: c.log.mark_consolidated(KEY, 3),
    "part of a row": lambda c: c.log.advance_consolidation_sub_offset(KEY, 0, 5, 0),
    "preference marker": lambda c: c.log.mark_prefs_consolidated(KEY, 2, 0),
    "reopen": lambda c: c.log.clear_closed(KEY),
}


def _no_count(*_args: Any, **_kwargs: Any) -> int:
    raise AssertionError("the whole transcript was counted again")


@pytest.mark.parametrize("name", list(_HEADER_REWRITES))
def test_a_change_of_the_first_line_keeps_the_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    chat = _Chat(tmp_path, random.Random(1), monkeypatch)
    for i in range(9):
        chat.log.append(KEY, "user", f"row {i}")
    if name == "reopen":
        chat.log.update_metadata(KEY, {"closed": True, "closed_at": 1.0})
    rows = chat.log._count_messages(KEY)
    size = chat.path.stat().st_size

    _HEADER_REWRITES[name](chat)

    assert chat.path.stat().st_size != size  # the line was written, at another length
    monkeypatch.setattr(transcript_count, "count_messages", _no_count)
    assert stored_count(chat.path) == rows


def test_a_repair_and_a_torn_state_line_keep_the_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.history_rewrite import drop_torn_state_line, repair_undecodable

    chat = _Chat(tmp_path, random.Random(1), monkeypatch)
    chat.foreign(chat.path.read_bytes() + b'{"role": "user", "content": "\xff"}\n')
    rows = chat.log._count_messages(KEY)

    log = chat.log
    with log._locked(KEY):
        repair_undecodable(log, KEY)

    assert b"\xff" not in chat.path.read_bytes()
    assert stored_count(chat.path) == count_messages(chat.path) == rows

    chat.foreign(chat.path.read_bytes() + history_state_line.MARK)
    assert chat.log._count_messages(KEY) == rows

    drop_torn_state_line(chat.path)

    assert history_state_line.MARK not in chat.path.read_bytes()
    assert stored_count(chat.path) == count_messages(chat.path) == rows


def test_a_compaction_stores_what_it_wrote(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    chat = _Chat(tmp_path, random.Random(1), monkeypatch)
    for i in range(9):
        chat.log.append(KEY, "user", f"row {i}")
    rows = chat.log._read_messages(KEY)

    chat.log.rewrite_session(KEY, [*rows[4:], {"_type": "metadata", "note": "not a row"}])

    assert stored_count(chat.path) == count_messages(chat.path) == len(rows) - 4


@pytest.mark.parametrize("damaged", [b"", b"{cut\n"])
def test_a_rotation_stores_what_it_kept_if_every_line_is_a_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damaged: bytes
) -> None:
    chat = _Chat(tmp_path, random.Random(1), monkeypatch)
    for i in range(30):
        chat.log.append(KEY, "user", f"row {i}")
    chat.foreign(chat.path.read_bytes() + damaged)
    rows = chat.log._count_messages(KEY)
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", 600)
    monkeypatch.setattr(history, "_SESSION_KEEP_LINES", 4)

    chat.log.append(KEY, "user", "the row that is one too many")

    left = count_messages(chat.path)
    assert 0 < left < rows
    # With a line that is no row, the lines it keeps are more than the rows.
    assert stored_count(chat.path) == (None if damaged else left)


def test_a_row_that_a_heal_takes_off_the_first_line_leaves_the_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A no-break space before the brace: no JSON for the metadata writers, which write a
    # new first line, and a row for the full count, which strips it.
    chat = _Chat(tmp_path, random.Random(1), monkeypatch)
    rows = count_messages(chat.path)
    rest = chat.path.read_bytes().partition(b"\n")[2]
    first = '\u00a0{"role": "user", "content": "damaged"}\n'.encode()
    for write in (chat.rename, chat.merge):
        chat.foreign(first + rest)
        assert chat.log._count_messages(KEY) == rows + 1
        write()
        assert json.loads(chat.path.read_bytes().partition(b"\n")[0])["_type"] == "metadata"
        assert stored_count(chat.path) == count_messages(chat.path) == rows


def test_an_open_chats_saves_keep_the_count_across_a_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state, slot, path = _primed(tmp_path, monkeypatch, 40)
    log = state.conversation_log
    key = path.stem
    rows = log._count_messages(key)
    assert rows == count_messages(path)
    with monkeypatch.context() as patched:
        patched.setattr(transcript_count, "count_messages", _no_count)
        for i in range(3):
            log.mark_consolidated(key, i + 1)
            assert stored_count(path) == rows
            slot.messages.append(_row(500 + i))
            slot._dirty = True
            assert _save_slot_to_history(state, slot) is True
            rows += 1
            assert stored_count(path) == rows
    assert count_messages(path) == rows
