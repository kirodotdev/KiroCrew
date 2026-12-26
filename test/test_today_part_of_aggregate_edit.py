"""``today_part_of_aggregate_edit`` keeps earlier days out of today's history file.

The Memory tab shows today's file and the earlier days as one document. A save that
leaves the earlier days as shown writes only today's part; any other edit is written whole.
"""

from __future__ import annotations

from kiro_crew.memory_history_edit import today_part_of_aggregate_edit

TODAY = "today line"
EARLIER = "## 2026-12-14\n\nyesterday line"
BASELINE = f"{TODAY}\n\n{EARLIER}"


class TestTodayPartOfAggregateEdit:
    def test_unchanged_earlier_days_leave_only_the_edited_today_text(self):
        submitted = f"today edited\n\n{EARLIER}"
        assert today_part_of_aggregate_edit(submitted, BASELINE, TODAY) == "today edited\n"

    def test_a_save_with_no_edit_returns_today_text_with_one_newline(self):
        assert today_part_of_aggregate_edit(BASELINE, BASELINE, TODAY) == f"{TODAY}\n"

    def test_trailing_newlines_before_the_earlier_days_collapse_to_one(self):
        submitted = f"today edited\n\n\n\n{EARLIER}"
        assert today_part_of_aggregate_edit(submitted, BASELINE, TODAY) == "today edited\n"

    def test_an_edit_to_an_earlier_day_is_written_whole(self):
        submitted = f"{TODAY}\n\n## 2026-12-14\n\nyesterday changed"
        assert today_part_of_aggregate_edit(submitted, BASELINE, TODAY) == submitted

    def test_a_whole_replacement_is_written_whole(self):
        assert today_part_of_aggregate_edit("new document", BASELINE, TODAY) == "new document"

    def test_deleting_all_of_today_leaves_an_empty_file(self):
        assert today_part_of_aggregate_edit(f"\n\n{EARLIER}", BASELINE, TODAY) == ""

    def test_with_no_today_file_the_whole_baseline_is_the_earlier_days(self):
        submitted = f"first note\n\n{BASELINE}"
        assert today_part_of_aggregate_edit(submitted, BASELINE, "") == "first note\n"

    def test_a_baseline_with_only_today_returns_the_submission_unchanged(self):
        assert today_part_of_aggregate_edit("edited", TODAY, TODAY) == "edited"

    def test_blank_earlier_days_return_the_submission_unchanged(self):
        assert today_part_of_aggregate_edit("edited\n\n", "x\n\n", "x") == "edited\n\n"
