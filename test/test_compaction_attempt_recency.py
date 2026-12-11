"""A session that begins a compaction again is the newest in the attempt table.

``begin_attempt`` bounds its token table by dropping the first key in insertion
order. These tests pin that a key which minted a fresh token is not the first key
to go, so the scoring run holding that token still publishes its record.
"""

from __future__ import annotations

import pytest

from kiro_crew.decisions.points import compaction_keep as point

POINT = point.POINT


@pytest.fixture(autouse=True)
def _fresh_tables():
    point.reset_records()
    yield
    point.reset_records()


def _fill(count: int) -> list[str]:
    keys = [f"session-{n}" for n in range(count)]
    for key in keys:
        point.begin_attempt(key)
    return keys


def test_a_re_begun_session_survives_the_next_newcomer():
    keys = _fill(point.MAX_PENDING_RECORDS)
    token = point.begin_attempt(keys[0])

    point.begin_attempt("newcomer")

    assert point._attempts.get(keys[0]) == token
    point.publish_record(keys[0], {"turn_id": "t", "point": POINT}, token)
    assert point.take_record(keys[0]) == {"turn_id": "t", "point": POINT}


def test_the_oldest_untouched_session_is_the_one_evicted():
    keys = _fill(point.MAX_PENDING_RECORDS)
    point.begin_attempt(keys[0])

    point.begin_attempt("newcomer")

    assert keys[1] not in point._attempts
    assert keys[0] in point._attempts
    assert "newcomer" in point._attempts
    assert len(point._attempts) == point.MAX_PENDING_RECORDS


def test_a_re_begin_on_a_full_table_evicts_nothing():
    keys = _fill(point.MAX_PENDING_RECORDS)

    point.begin_attempt(keys[0])

    assert set(point._attempts) == set(keys)


def test_a_re_begun_session_drops_its_previous_record_and_gets_a_new_token():
    first = point.begin_attempt("s")
    point.publish_record("s", {"turn_id": "a"}, first)

    second = point.begin_attempt("s")

    assert second > first
    assert point.take_record("s") is None
    point.publish_record("s", {"turn_id": "stale"}, first)
    assert point.take_record("s") is None
