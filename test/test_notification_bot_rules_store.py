"""The learned Bot note rules store (``notifications/bot_rules.py``, rfc-bots-learn-when-to-ping).

Two answers in a row of one kind, on two notes from one Bot and one source, make the
pair's rule; each note counts once; Undo drops the rule and the pair's answers. The
file is written atomically (a temp file renamed over it) and read fail-soft: any
file that is not a whole record reads as no rules, and it is renamed aside before
the next write. A failed write leaves the previous record and memory as they were.
"""

from __future__ import annotations

import json
import logging
import os
import stat
import sys
import time
from pathlib import Path

import pytest

from kiro_crew.notifications import bot_rules
from kiro_crew.notifications.bot_rules import BotNoteRules, BotRuleError, apply_rule

NOW = 1_800_000_000.0
SINCE = "2027-01-15T08:00:00+00:00"
RULE_ID = "a" * 32
BOT = "builder"
SOURCE = "system.member"
TS = [f"2026-12-16T00:00:0{i}.000+00:00" for i in range(5)]


# Which answers count, as `BotNoteRules.record_answer` alone decides it: one answer per
# note, and the newest answer wins; a pair's window holds its last two notes in answer
# order; a rule forms when both hold the same answer, and its `from` is the window, so
# the note whose answer made it is last. Undo empties the pair's window and the notes
# keep their answers. Each (Bot, source) pair has its own window.
# A case is (steps, rules as (bot, source, rule, from), window as (bot, source, note, answer));
# a step is (bot, source, note, answer[, UNSAVED]) or (UNDO, bot, source), and a note
# is an index into TS. UNSAVED leaves the note's stored answer unchanged.
UNDO = "undo"
UNSAVED = "unsaved"
OTHER_BOT = "tester"
OTHER_SOURCE = "system.agent"
WINDOW_CASES: dict[str, tuple[list, list, list]] = {
    "a new answer": (
        [(BOT, SOURCE, 0, "sooner")],
        [],
        [(BOT, SOURCE, 0, "sooner")],
    ),
    "two matching answers make the rule": (
        [(BOT, SOURCE, 0, "later"), (BOT, SOURCE, 1, "later")],
        [(BOT, SOURCE, "digest", [0, 1])],
        [(BOT, SOURCE, 0, "later"), (BOT, SOURCE, 1, "later")],
    ),
    "the same answer again on one note": (
        [(BOT, SOURCE, 0, "later"), (BOT, SOURCE, 0, "later")],
        [],
        [(BOT, SOURCE, 0, "later")],
    ),
    "a failed note write: the window outranks the note's older answer": (
        [
            (BOT, SOURCE, 0, "sooner"),
            (BOT, SOURCE, 0, "later", UNSAVED),
            (BOT, SOURCE, 0, "sooner"),
            (BOT, SOURCE, 1, "later"),
        ],
        [],
        [(BOT, SOURCE, 0, "sooner"), (BOT, SOURCE, 1, "later")],
    ),
    "a changed answer makes its note the newest": (
        [(BOT, SOURCE, 0, "sooner"), (BOT, SOURCE, 1, "later"), (BOT, SOURCE, 0, "later")],
        [(BOT, SOURCE, "digest", [1, 0])],
        [(BOT, SOURCE, 1, "later"), (BOT, SOURCE, 0, "later")],
    ),
    "a changed answer counts in its new place": (
        [
            (BOT, SOURCE, 0, "sooner"),
            (BOT, SOURCE, 1, "later"),
            (BOT, SOURCE, 0, "not_needed"),
            (BOT, SOURCE, 2, "not_needed"),
        ],
        [(BOT, SOURCE, "silent", [0, 2])],
        [(BOT, SOURCE, 0, "not_needed"), (BOT, SOURCE, 2, "not_needed")],
    ),
    "the same answer again on an older note": (
        [
            (BOT, SOURCE, 0, "later"),
            (BOT, SOURCE, 1, "sooner"),
            (BOT, SOURCE, 2, "later"),
            (BOT, SOURCE, 0, "later"),
        ],
        [],
        [(BOT, SOURCE, 1, "sooner"), (BOT, SOURCE, 2, "later")],
    ),
    "a changed answer on an older note joins as the newest": (
        [
            (BOT, SOURCE, 0, "later"),
            (BOT, SOURCE, 1, "sooner"),
            (BOT, SOURCE, 2, "sooner"),
            (BOT, SOURCE, 0, "not_needed"),
        ],
        [(BOT, SOURCE, "now", [1, 2])],
        [(BOT, SOURCE, 2, "sooner"), (BOT, SOURCE, 0, "not_needed")],
    ),
    "a differing answer keeps the rule": (
        [(BOT, SOURCE, 0, "later"), (BOT, SOURCE, 1, "later"), (BOT, SOURCE, 2, "sooner")],
        [(BOT, SOURCE, "digest", [0, 1])],
        [(BOT, SOURCE, 1, "later"), (BOT, SOURCE, 2, "sooner")],
    ),
    "two matching answers of another kind replace the rule": (
        [
            (BOT, SOURCE, 0, "later"),
            (BOT, SOURCE, 1, "later"),
            (BOT, SOURCE, 2, "not_needed"),
            (BOT, SOURCE, 3, "not_needed"),
        ],
        [(BOT, SOURCE, "silent", [2, 3])],
        [(BOT, SOURCE, 2, "not_needed"), (BOT, SOURCE, 3, "not_needed")],
    ),
    "undo empties the window": (
        [
            (BOT, SOURCE, 0, "later"),
            (BOT, SOURCE, 1, "later"),
            (UNDO, BOT, SOURCE),
            (BOT, SOURCE, 2, "later"),
        ],
        [],
        [(BOT, SOURCE, 2, "later")],
    ),
    "after undo the same answer on an earlier note changes nothing": (
        [
            (BOT, SOURCE, 0, "later"),
            (BOT, SOURCE, 1, "later"),
            (UNDO, BOT, SOURCE),
            (BOT, SOURCE, 1, "later"),
            (BOT, SOURCE, 2, "later"),
        ],
        [],
        [(BOT, SOURCE, 2, "later")],
    ),
    "two Bots keep their own windows": (
        [(BOT, SOURCE, 0, "later"), (OTHER_BOT, SOURCE, 1, "later")],
        [],
        [(BOT, SOURCE, 0, "later"), (OTHER_BOT, SOURCE, 1, "later")],
    ),
    "two sources keep their own windows": (
        [(BOT, SOURCE, 0, "later"), (BOT, OTHER_SOURCE, 1, "later")],
        [],
        [(BOT, SOURCE, 0, "later"), (BOT, OTHER_SOURCE, 1, "later")],
    ),
}


@pytest.fixture(name="home")
def home_fixture(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr("kiro_crew.notifications.bot_rules.config_dir", lambda: tmp_path)
    return tmp_path


def _store() -> BotNoteRules:
    return BotNoteRules(clock=lambda: NOW)


def _record(home: Path) -> dict:
    return json.loads((home / bot_rules.FILE_NAME).read_text(encoding="utf-8"))


def _asides(home: Path) -> list[Path]:
    return sorted(home.glob(f"{bot_rules.FILE_NAME}.corrupt-*"))


def _warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    """The warnings the store's own logger wrote."""
    return [
        record
        for record in caplog.records
        if record.name == bot_rules.__name__ and record.levelno >= logging.WARNING
    ]


class TestReading:
    def test_an_absent_file_reads_as_no_rules_and_is_not_created(self, home: Path) -> None:
        store = _store()
        assert store.load() is True
        assert store.rules() == []
        assert store.rule_for(BOT, SOURCE) is None
        assert not (home / bot_rules.FILE_NAME).exists()

    def test_the_pre_created_empty_record_reads_as_no_rules_without_a_warning(
        self, home: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        (home / bot_rules.FILE_NAME).write_text("{}\n", encoding="utf-8")
        with caplog.at_level(logging.WARNING, logger=bot_rules.__name__):
            store = _store()
        assert store.rules() == []
        assert _warnings(caplog) == []
        store.record_answer(BOT, SOURCE, TS[0], "later")
        assert _asides(home) == []

    @pytest.mark.parametrize(
        "text",
        [
            "[]",
            '"rules"',
            '{"rules": "now"}',
            '{"answers": 3}',
            "{not json",
            '{"rules": [{"bot": "builder", "source": "system.member", "rule": "dig',
        ],
        ids=["list", "string", "rules-not-a-list", "answers-not-a-list", "invalid", "torn"],
    )
    def test_a_damaged_file_reads_as_no_rules_and_is_set_aside_once_before_the_next_write(
        self, home: Path, caplog: pytest.LogCaptureFixture, text: str
    ) -> None:
        record = home / bot_rules.FILE_NAME
        record.write_text(text, encoding="utf-8")
        damaged = record.stat().st_ino
        with caplog.at_level(logging.WARNING, logger=bot_rules.__name__):
            store = _store()
        assert store.rules() == []
        assert len(_warnings(caplog)) == 1
        store.record_answer(BOT, SOURCE, TS[0], "later")
        (aside,) = _asides(home)
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(NOW))
        assert aside.name == f"{bot_rules.FILE_NAME}.corrupt-{stamp}"
        assert aside.read_text(encoding="utf-8") == text
        # Renamed, not copied: the damaged file itself now has the aside name.
        assert aside.stat().st_ino == damaged
        assert _record(home)["answers"] == [
            {"bot": BOT, "source": SOURCE, "ts": TS[0], "answer": "later"}
        ]
        store.record_answer(BOT, SOURCE, TS[1], "sooner")
        assert len(_asides(home)) == 1, "only the first write after a damaged read sets it aside"

    def test_a_write_that_fails_after_the_set_aside_does_not_set_aside_again(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (home / bot_rules.FILE_NAME).write_text("{not json", encoding="utf-8")
        store = _store()

        def _fail(path, data):
            raise OSError("no space left on device")

        with monkeypatch.context() as patched:
            patched.setattr(bot_rules, "atomic_write", _fail)
            with pytest.raises(OSError):
                store.record_answer(BOT, SOURCE, TS[0], "later")
        (aside,) = _asides(home)
        assert aside.read_text(encoding="utf-8") == "{not json"
        assert not (home / bot_rules.FILE_NAME).exists()
        store.record_answer(BOT, SOURCE, TS[0], "later")
        assert _asides(home) == [aside]
        assert len(_record(home)["answers"]) == 1

    def test_an_empty_file_reads_as_no_rules_and_leaves_nothing_aside(self, home: Path) -> None:
        (home / bot_rules.FILE_NAME).write_text("", encoding="utf-8")
        store = _store()
        assert store.rules() == []
        store.record_answer(BOT, SOURCE, TS[0], "later")
        assert _asides(home) == []
        assert len(_record(home)["answers"]) == 1

    def test_invalid_rows_are_dropped_and_the_rest_are_read(self, home: Path) -> None:
        good_rule = {
            "bot": BOT,
            "source": SOURCE,
            "rule": "digest",
            "since": SINCE,
            "from": TS[:2],
            "id": RULE_ID,
        }
        good_answer = {"bot": BOT, "source": SOURCE, "ts": TS[1], "answer": "later"}
        rows = {
            "rules": [
                good_rule,
                {**good_rule, "bot": "Not A Slug"},
                {**good_rule, "source": "s" * 129, "bot": "other"},
                {**good_rule, "rule": "loud", "bot": "third"},
                {**good_rule, "from": [TS[0]], "bot": "fourth"},
                {key: value for key, value in good_rule.items() if key != "id"},
                "not a row",
            ],
            "answers": [good_answer, {**good_answer, "answer": "never"}, {**good_answer, "ts": ""}],
        }
        (home / bot_rules.FILE_NAME).write_text(json.dumps(rows), encoding="utf-8")
        store = _store()
        assert store.rules() == [good_rule]
        assert store.rule_for(BOT, SOURCE)["rule"] == "digest"
        assert store.rule_for("other", "s" * 129) is None

    def test_a_file_it_cannot_read_is_left_as_it_is_until_a_read_succeeds(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        record = home / bot_rules.FILE_NAME
        rule = {
            "bot": BOT,
            "source": SOURCE,
            "rule": "digest",
            "since": SINCE,
            "from": TS[:2],
            "id": RULE_ID,
        }
        answers = [{"bot": BOT, "source": SOURCE, "ts": ts, "answer": "later"} for ts in TS[:2]]
        record.write_text(json.dumps({"rules": [rule], "answers": answers}), encoding="utf-8")
        before = record.read_bytes()
        real_read = bot_rules._read_bytes
        reads = {"fail": True}

        def _read_bytes(path: Path) -> bytes | None:
            if reads["fail"]:
                raise OSError(5, "Input/output error")
            return real_read(path)

        monkeypatch.setattr(bot_rules, "_read_bytes", _read_bytes)
        with caplog.at_level(logging.WARNING, logger=bot_rules.__name__):
            store = _store()
        assert len(_warnings(caplog)) == 1
        assert store.load() is False
        assert store.rules() == [] and store.rule_for(BOT, SOURCE) is None
        with pytest.raises(bot_rules.BotRulesUnreadable):
            store.record_answer(BOT, SOURCE, TS[2], "sooner")
        with pytest.raises(bot_rules.BotRulesUnreadable):
            store.remove(BOT, SOURCE, RULE_ID)
        assert record.read_bytes() == before
        assert _asides(home) == []
        reads["fail"] = False
        assert store.load() is True
        assert store.record_answer(BOT, SOURCE, TS[2], "sooner") is None
        assert store.rules() == [rule]
        assert _asides(home) == []

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="a FIFO is a POSIX file type")
    def test_a_fifo_at_the_path_neither_blocks_nor_is_written_and_reads_as_unreadable(
        self, home: Path
    ) -> None:
        record = home / bot_rules.FILE_NAME
        os.mkfifo(record)
        # A blocking open of a FIFO with no writer never returns, so without the
        # non-blocking open this load would hang until the test's timeout.
        store = _store()
        assert store.rules() == [] and store.load() is False
        with pytest.raises(bot_rules.BotRulesUnreadable):
            store.record_answer(BOT, SOURCE, TS[0], "later")
        assert stat.S_ISFIFO(os.lstat(record).st_mode), "nothing was written over the FIFO"
        assert _asides(home) == []

    @pytest.mark.skipif(sys.platform == "win32", reason="Windows refuses to open a directory")
    def test_a_directory_at_the_path_is_unreadable_and_every_descriptor_is_closed(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        record = home / bot_rules.FILE_NAME
        record.mkdir()
        opened: list[int] = []
        closed: list[int] = []
        real_open = os.open
        real_close = os.close

        def _open(path, flags):
            fd = real_open(path, flags)
            if os.fspath(path) == os.fspath(record):
                opened.append(fd)
            return fd

        def _close(fd):
            closed.append(fd)
            real_close(fd)

        monkeypatch.setattr(os, "open", _open)
        monkeypatch.setattr(os, "close", _close)
        store = _store()
        assert store.load() is False and store.rules() == []
        with pytest.raises(bot_rules.BotRulesUnreadable):
            store.record_answer(BOT, SOURCE, TS[0], "later")
        assert opened and opened == closed
        assert record.is_dir()
        assert _asides(home) == []

    def test_a_file_over_the_size_limit_is_unreadable_and_is_not_written(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        record = home / bot_rules.FILE_NAME
        answers = [{"bot": BOT, "source": SOURCE, "ts": ts, "answer": "later"} for ts in TS[:2]]
        before = json.dumps({"rules": [], "answers": answers}).encode("utf-8")
        record.write_bytes(before)
        monkeypatch.setattr(bot_rules, "_MAX_RECORD_BYTES", len(before) - 1)
        store = _store()
        assert store.load() is False and store.rules() == []
        with pytest.raises(bot_rules.BotRulesUnreadable):
            store.record_answer(BOT, SOURCE, TS[2], "sooner")
        with pytest.raises(bot_rules.BotRulesUnreadable):
            store.remove(BOT, SOURCE, RULE_ID)
        assert record.read_bytes() == before
        assert _asides(home) == []

    def test_a_store_built_not_to_load_reads_nothing_until_load(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        first = _store()
        first.record_answer(BOT, SOURCE, TS[0], "not_needed")
        first.record_answer(BOT, SOURCE, TS[1], "not_needed")
        reads: list[Path] = []
        real_read = bot_rules._read_bytes
        monkeypatch.setattr(
            bot_rules, "_read_bytes", lambda path: reads.append(path) or real_read(path)
        )
        store = BotNoteRules(clock=lambda: NOW, load=False)
        assert reads == [] and store.rule_for(BOT, SOURCE) is None
        store.load()
        assert len(reads) == 1 and store.rules() == first.rules()
        store.load()
        assert len(reads) == 1, "a read that succeeded is not repeated"

    def test_a_write_before_the_load_reads_the_file_first(self, home: Path) -> None:
        first = _store()
        first.record_answer(BOT, SOURCE, TS[0], "not_needed")
        first.record_answer(BOT, SOURCE, TS[1], "not_needed")
        store = BotNoteRules(clock=lambda: NOW, load=False)
        assert store.record_answer(BOT, SOURCE, TS[2], "sooner") is None
        assert store.rule_for(BOT, SOURCE)["rule"] == "silent"
        assert _record(home)["rules"] == first.rules()

    def test_a_record_round_trips_through_a_new_store(self, home: Path) -> None:
        store = _store()
        store.record_answer(BOT, SOURCE, TS[0], "not_needed")
        store.record_answer(BOT, SOURCE, TS[1], "not_needed")
        again = _store()
        assert again.rule_for(BOT, SOURCE)["rule"] == "silent"
        assert again.rules() == store.rules()
        # The pair's answers came back too: one more answer of another kind keeps the rule.
        assert again.record_answer(BOT, SOURCE, TS[2], "sooner") is None
        assert again.rule_for(BOT, SOURCE)["rule"] == "silent"


class TestAnswersMakeRules:
    def test_two_in_a_row_make_the_rule(self, home: Path) -> None:
        store = _store()
        assert store.record_answer(BOT, SOURCE, TS[0], "later") is None
        made = store.record_answer(BOT, SOURCE, TS[1], "later")
        assert made == {
            "bot": BOT,
            "source": SOURCE,
            "rule": "digest",
            "since": "2027-01-15T08:00:00+00:00",
            "from": [TS[0], TS[1]],
            "id": made["id"],
        }
        assert len(made["id"]) == 32 and set(made["id"]) <= set("0123456789abcdef")
        assert store.rule_for(BOT, SOURCE)["rule"] == "digest"
        assert _record(home)["rules"] == [made]

    def test_the_same_answer_twice_on_one_note_counts_once(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        store = _store()
        store.record_answer(BOT, SOURCE, TS[0], "later")
        writes: list[Path] = []
        monkeypatch.setattr(bot_rules, "atomic_write", lambda path, data: writes.append(path))
        assert store.record_answer(BOT, SOURCE, TS[0], "later") is None
        assert store.rules() == []
        assert writes == [], "a repeated answer writes nothing"

    def test_a_rule_already_in_force_is_not_made_again(self, home: Path) -> None:
        store = _store()
        store.record_answer(BOT, SOURCE, TS[0], "later")
        made = store.record_answer(BOT, SOURCE, TS[1], "later")
        assert store.record_answer(BOT, SOURCE, TS[2], "later") is None
        assert store.rules() == [made]

    @pytest.mark.parametrize(
        "steps,rules,window", list(WINDOW_CASES.values()), ids=list(WINDOW_CASES)
    )
    def test_which_answers_count(self, home: Path, steps: list, rules: list, window: list) -> None:
        store = _store()
        notes: dict[str, str] = {}  # each note's stored answer, as the feedback route keeps it
        for step in steps:
            if step[0] == UNDO:
                current = next(
                    rule
                    for rule in store.rules()
                    if (rule["bot"], rule["source"]) == (step[1], step[2])
                )
                store.remove(step[1], step[2], current["id"])
                continue
            bot, source, note, answer, *flags = step
            store.record_answer(bot, source, TS[note], answer, carried=notes.get(TS[note]))
            if UNSAVED not in flags:
                notes[TS[note]] = answer
        made = [
            (r["bot"], r["source"], r["rule"], [TS.index(t) for t in r["from"]])
            for r in store.rules()
        ]
        assert made == rules
        record = _record(home)
        assert record["rules"] == store.rules()
        assert [
            (a["bot"], a["source"], TS.index(a["ts"]), a["answer"]) for a in record["answers"]
        ] == window


class TestRemove:
    def test_remove_drops_the_rule_and_the_pairs_answers(self, home: Path) -> None:
        store = _store()
        store.record_answer(BOT, SOURCE, TS[0], "later")
        store.record_answer(BOT, SOURCE, TS[1], "later")
        store.record_answer(BOT, "system.monitor", TS[2], "sooner")
        current = store.rule_for(BOT, SOURCE)
        assert current is not None
        assert store.remove(BOT, SOURCE, current["id"]) is True
        assert store.rule_for(BOT, SOURCE) is None
        assert _record(home) == {
            "rules": [],
            "answers": [{"bot": BOT, "source": "system.monitor", "ts": TS[2], "answer": "sooner"}],
        }
        # The answers went too, so one more answer starts a new count.
        assert store.record_answer(BOT, SOURCE, TS[3], "later") is None

    def test_removing_a_pair_with_answers_only_keeps_the_answers(self, home: Path) -> None:
        store = _store()
        store.record_answer(BOT, SOURCE, TS[0], "later")
        assert store.remove(BOT, SOURCE, RULE_ID) is False
        assert _record(home) == {
            "rules": [],
            "answers": [{"bot": BOT, "source": SOURCE, "ts": TS[0], "answer": "later"}],
        }

    def test_removing_an_unknown_pair_writes_nothing(self, home: Path) -> None:
        assert _store().remove(BOT, SOURCE, RULE_ID) is False
        assert not (home / bot_rules.FILE_NAME).exists()

    def test_undo_of_a_replaced_rule_removes_nothing(self, home: Path) -> None:
        store = _store()
        for ts in TS[:2]:
            store.record_answer(BOT, SOURCE, ts, "later")
        old_id = store.rules()[0]["id"]
        for ts in TS[:2]:
            store.record_answer(BOT, SOURCE, ts, "not_needed")
        assert store.remove(BOT, SOURCE, old_id) is False
        assert [(row["rule"], row["from"]) for row in store.rules()] == [("silent", TS[:2])]
        assert _record(home)["answers"] == [
            {"bot": BOT, "source": SOURCE, "ts": ts, "answer": "not_needed"} for ts in TS[:2]
        ]

    def test_undo_of_a_re_made_identical_rule_removes_nothing(self, home: Path) -> None:
        store = _store()
        old_id = ""
        for answer in ("later", "sooner", "later"):
            for ts in TS[:2]:
                store.record_answer(BOT, SOURCE, ts, answer)
            if answer == "later" and not old_id:
                old_id = store.rules()[0]["id"]
        current = store.rules()[0]
        assert current["rule"] == "digest" and current["id"] != old_id
        assert store.remove(BOT, SOURCE, old_id) is False
        assert store.rules() == [current]
        assert _record(home)["answers"] == [
            {"bot": BOT, "source": SOURCE, "ts": ts, "answer": "later"} for ts in TS[:2]
        ]
        assert store.remove(BOT, SOURCE, current["id"]) is True


class TestWrites:
    def test_a_failed_write_keeps_the_previous_record_readable(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        store = _store()
        store.record_answer(BOT, SOURCE, TS[0], "later")
        made = store.record_answer(BOT, SOURCE, TS[1], "later")
        assert made is not None
        before = (home / bot_rules.FILE_NAME).read_bytes()

        def _fail(staged, path, *, budget_s=None):
            raise OSError("no space left on device")

        # The new record is written in full beside the old one; only its rename fails.
        with monkeypatch.context() as patched:
            patched.setattr("kiro_crew.atomic_write.replace_with_retry", _fail)
            with pytest.raises(OSError):
                store.remove(BOT, SOURCE, made["id"])
        assert (home / bot_rules.FILE_NAME).read_bytes() == before
        assert _store().rules() == [made]

    def test_a_record_over_the_size_limit_is_refused_before_file_or_memory_changes(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        store = _store()
        store.record_answer(BOT, SOURCE, TS[0], "later")
        made = store.record_answer(BOT, SOURCE, TS[1], "later")
        assert made is not None
        current = store.rules()
        record = home / bot_rules.FILE_NAME
        before = record.read_bytes()
        monkeypatch.setattr(bot_rules, "_MAX_RECORD_BYTES", len(before))

        with pytest.raises(OSError, match="would be over"):
            store.record_answer(OTHER_BOT, OTHER_SOURCE, TS[2], "later")
        assert record.read_bytes() == before
        assert store.rules() == current
        fresh = _store()
        assert fresh.load() is True and fresh.rules() == current

        monkeypatch.setattr(bot_rules, "_MAX_RECORD_BYTES", 16 << 20)
        assert store.record_answer(OTHER_BOT, OTHER_SOURCE, TS[3], "later") is None

    @pytest.mark.parametrize(
        ("bot", "source", "ts", "answer"),
        [
            ("Not A Slug", SOURCE, TS[0], "later"),
            ("", SOURCE, TS[0], "later"),
            (None, SOURCE, TS[0], "later"),
            (BOT, "", TS[0], "later"),
            (BOT, "s" * 129, TS[0], "later"),
            (BOT, None, TS[0], "later"),
            (BOT, SOURCE, "", "later"),
            (BOT, SOURCE, "t" * 65, "later"),
            (BOT, SOURCE, TS[0], "maybe"),
            (BOT, SOURCE, TS[0], None),
        ],
    )
    def test_an_invalid_answer_is_refused_and_writes_nothing(
        self, home: Path, bot, source, ts, answer
    ) -> None:
        store = _store()
        with pytest.raises(BotRuleError):
            store.record_answer(bot, source, ts, answer)
        assert not (home / bot_rules.FILE_NAME).exists()

    @pytest.mark.parametrize(("bot", "source"), [("Not A Slug", SOURCE), (BOT, ""), (BOT, 7)])
    def test_an_invalid_rule_to_remove_is_refused(self, home: Path, bot, source) -> None:
        with pytest.raises(BotRuleError):
            _store().remove(bot, source, RULE_ID)

    def test_a_failed_write_leaves_memory_unchanged(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        store = _store()
        store.record_answer(BOT, SOURCE, TS[0], "later")
        store.record_answer(BOT, SOURCE, TS[1], "later")
        current = store.rule_for(BOT, SOURCE)
        assert current is not None
        written = _record(home)

        def _fail(path, data):
            raise OSError("read-only file system")

        with monkeypatch.context() as patched:
            patched.setattr(bot_rules, "atomic_write", _fail)
            with pytest.raises(OSError):
                store.record_answer(BOT, SOURCE, TS[0], "sooner")
            with pytest.raises(OSError):
                store.record_answer(BOT, SOURCE, TS[1], "sooner")
            with pytest.raises(OSError):
                store.remove(BOT, SOURCE, current["id"])
        assert store.rule_for(BOT, SOURCE)["rule"] == "digest"
        assert _record(home) == written
        # Repeating the window's answer proves the failed answers never counted.
        assert store.record_answer(BOT, SOURCE, TS[0], "later") is None
        assert [rule["rule"] for rule in store.rules()] == ["digest"]

    def test_the_record_holds_no_note_text(self, home: Path) -> None:
        store = _store()
        store.record_answer(BOT, SOURCE, TS[0], "later")
        store.record_answer(BOT, SOURCE, TS[1], "later")
        record = _record(home)
        assert set(record) == {"rules", "answers"}
        assert {key for row in record["rules"] for key in row} == {
            "bot",
            "source",
            "rule",
            "since",
            "from",
            "id",
        }
        assert {key for row in record["answers"] for key in row} == {
            "bot",
            "source",
            "ts",
            "answer",
        }


class TestApplyRule:
    def test_tell_me_now_raises_a_passive_note_and_says_so(self) -> None:
        note = {"priority": "passive"}
        apply_rule(note, {"rule": "now", "id": RULE_ID})
        assert note == {"priority": "default", "learned_rule": "now", "learned_rule_id": RULE_ID}

    @pytest.mark.parametrize("priority", ["default", "critical"])
    def test_tell_me_now_leaves_a_higher_priority_unstamped(self, priority: str) -> None:
        note = {"priority": priority}
        apply_rule(note, {"rule": "now", "id": RULE_ID})
        assert note == {"priority": priority}

    def test_hold_for_my_digest_lands_quietly_and_held(self) -> None:
        note = {"priority": "default"}
        apply_rule(note, {"rule": "digest", "id": RULE_ID})
        assert note == {
            "priority": "passive",
            "learned_rule": "digest",
            "learned_rule_id": RULE_ID,
            "held": True,
        }

    def test_dont_tell_me_silences(self) -> None:
        note = {"priority": "default"}
        apply_rule(note, {"rule": "silent", "id": RULE_ID})
        assert note == {
            "priority": "passive",
            "silenced": True,
            "learned_rule": "silent",
            "learned_rule_id": RULE_ID,
        }

    def test_no_rule_changes_nothing(self) -> None:
        note = {"priority": "passive"}
        apply_rule(note, None)
        assert note == {"priority": "passive"}
