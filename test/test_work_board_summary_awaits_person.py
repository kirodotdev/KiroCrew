"""A summary row says whether its ask waits on a person, as the compact row does.

With the runtime fabric on, a conductor past about 30 items reads ``summary=true``
instead of the compact read (``fabric_texts_on.ON_TEXTS["act_by_status"]``), and the
same text's last rule leaves a report alone while its row reads
``awaits_person: true``. So a listed summary row carries the flag, or a patrol on a
large board answers an ask a person still holds.
"""

from __future__ import annotations

from kiro_crew import fabric_texts_on, work_board_summary


def _listed(**fields):
    row = {"item_id": "it_0000000a", "state": "open", "worker_session_key": "w-1", **fields}
    return work_board_summary.build([row], {})["needs_you"]


def test_the_patrol_rule_the_summary_serves_reads_the_flag():
    text = fabric_texts_on.ON_TEXTS["act_by_status"]
    assert "summary=true" in text and "`awaits_person: true`" in text


def test_a_listed_row_carries_awaits_person_either_way():
    (held,) = _listed(status="question", awaits_person=True)
    (unanswered,) = _listed(status="question", awaits_person=False)
    assert (held["awaits_person"], unanswered["awaits_person"]) == (True, False)
    assert held["needs"] == unanswered["needs"] == ["question"]
