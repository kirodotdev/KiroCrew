from __future__ import annotations

import pytest

from kiro_crew.task_review_verdict import (
    _first_of,
    _is_answer,
    _is_rejection,
    read_review_verdict,
)


class TestIsAnswer:
    @pytest.mark.parametrize(
        "value",
        [
            {"ok": True},
            {"ok": False},
            {"ok": False, "issue": "missing test"},
        ],
    )
    def test_the_prompted_shapes_are_answers(self, value: dict) -> None:
        assert _is_answer(value)

    @pytest.mark.parametrize(
        "value",
        [
            {"ok": "yes"},
            {"ok": 1},
            {"issue": "no ok key"},
            {"ok": True, "extra": 1},
            {},
            ["ok"],
            "ok",
            None,
        ],
    )
    def test_anything_else_is_not(self, value: object) -> None:
        assert not _is_answer(value)


class TestIsRejection:
    def test_false_ok_with_issue(self) -> None:
        assert _is_rejection({"ok": False, "issue": "bad"})

    def test_falsy_ok_counts(self) -> None:
        assert _is_rejection({"ok": 0, "issue": "bad"})

    def test_extra_keys_are_allowed(self) -> None:
        assert _is_rejection({"ok": False, "issue": "bad", "line": 3})

    @pytest.mark.parametrize(
        "value",
        [
            {"ok": False},
            {"ok": True, "issue": "approved anyway"},
            {"issue": "no ok key"},
            "not a dict",
            None,
        ],
    )
    def test_everything_else_is_not(self, value: object) -> None:
        assert not _is_rejection(value)


class TestFirstOf:
    def test_only_the_first_match_holds(self) -> None:
        first = _first_of(lambda value: value > 1)
        assert [first(0), first(2), first(3), first(2)] == [False, True, False, False]

    def test_non_matches_do_not_use_it_up(self) -> None:
        first = _first_of(lambda value: value == "hit")
        assert not first("miss")
        assert first("hit")

    def test_each_call_to_first_of_starts_fresh(self) -> None:
        def wanted(value: int) -> bool:
            return value == 1

        assert _first_of(wanted)(1)
        assert _first_of(wanted)(1)


class TestReadReviewVerdict:
    def test_pure_approval(self) -> None:
        assert read_review_verdict('{"ok": true}') == {"ok": True}

    def test_pure_rejection(self) -> None:
        text = '{"ok": false, "issue": "bad"}'
        assert read_review_verdict(text) == {"ok": False, "issue": "bad"}

    def test_a_quoted_object_before_the_answer_is_skipped(self) -> None:
        text = 'The change adds {"a": 1} to the config. Verdict: {"ok": true}'
        assert read_review_verdict(text) == {"ok": True}

    def test_a_quoted_object_after_the_answer_is_skipped(self) -> None:
        text = 'Verdict: {"ok": true}. The fixture holds {"a": 1}.'
        assert read_review_verdict(text) == {"ok": True}

    def test_a_later_rejection_beats_an_earlier_approval(self) -> None:
        text = '{"ok": true} was quoted, but {"ok": false, "issue": "x"} is my verdict'
        assert read_review_verdict(text) == {"ok": False, "issue": "x"}

    def test_a_rejection_beats_an_earlier_quoted_answer_with_extra_keys(self) -> None:
        text = '{"ok": true, "extra": 1} {"ok": false, "issue": "q"}'
        assert read_review_verdict(text) == {"ok": False, "issue": "q"}

    def test_the_first_rejection_wins(self) -> None:
        text = '{"ok": false, "issue": "one"} {"ok": false, "issue": "two"}'
        assert read_review_verdict(text) == {"ok": False, "issue": "one"}

    def test_a_falsy_ok_rejection_is_returned(self) -> None:
        assert read_review_verdict('{"ok": 0, "issue": "z"}') == {"ok": 0, "issue": "z"}

    def test_the_first_answer_wins_when_there_is_no_rejection(self) -> None:
        assert read_review_verdict('{"ok": true} then {"ok": false}') == {"ok": True}

    def test_a_rejection_without_an_issue_is_still_an_answer(self) -> None:
        assert read_review_verdict('{"ok": false}') == {"ok": False}

    def test_no_json_gives_none(self) -> None:
        assert read_review_verdict("looks fine to me") is None

    def test_a_rejection_in_a_reply_that_ends_mid_value_still_rejects(self) -> None:
        rejection = {"ok": False, "issue": "x"}
        wrapped = '{"review": {"ok": false, "issue": "x"}, "notes": "the st'
        assert read_review_verdict(wrapped) == rejection
        after = '{"a": 1} {"ok": false, "issue": "x"} The diff adds [{"b": '
        assert read_review_verdict(after) == rejection
        assert read_review_verdict('{"review": {"ok": 0}, "notes": "the st') == {"ok": 0}

    @pytest.mark.parametrize("fenced, first", [("[]", None), ("{}", {})])
    def test_a_quote_after_a_fenced_value_is_not_the_verdict(
        self, fenced: str, first: dict | None
    ) -> None:
        text = f'```json\n{fenced}\n```\nThe API returns {{"ok": false, "status": 404}}.'
        assert read_review_verdict(text) == first

    def test_a_reply_with_no_answer_reads_as_the_first_object(self) -> None:
        assert read_review_verdict('{"a": 1} {"b": 2}') == {"a": 1}
