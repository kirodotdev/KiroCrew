"""A session the search's listing leaves out is named, not blamed on the scan window.

Session search never lists a stateless cron run's transcript, and folds a stacked
``dashboard_dashboard_<x>`` onto ``dashboard_<x>``, keeping the newer. A golden set
holding such an id is refused, rightly, but the refusal names each such id and its
cause: raising ``session.search_scan_window`` cannot bring it back. The window is
named only when it cut sessions the listing holds.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew import history
from kiro_crew.eval.bench.session_recall import (
    SessionGoldenSet,
    SessionGoldenSetError,
    run_session_recall,
)

_CRON_RUN = "cron_3f9a1c2e_7b44d0a1"
_DASHBOARD = "dashboard_chat-1-1765900000"
_STACKED = "dashboard_dashboard_chat-1-1765900000"


def _session(session_id: str, age_days: int, text: str) -> dict:
    return {
        "id": session_id,
        "age_days": age_days,
        "messages": [{"role": "user", "content": text}],
    }


def _golden(tmp_path: Path, *extra: dict) -> SessionGoldenSet:
    raw = {
        "name": "left-out",
        "sessions": [
            _session(_DASHBOARD, 1, "the uploader retries when the bucket returns 503"),
            _session("lunch", 3, "lunch plans for friday"),
            *extra,
        ],
        "queries": [
            {
                "id": "q-upload",
                "class": "literal",
                "query": "returns 503",
                "gold_session_ids": [_DASHBOARD],
            }
        ],
    }
    path = tmp_path / "golden.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    return SessionGoldenSet.from_json(path)


def _refusal(golden: SessionGoldenSet) -> str:
    with pytest.raises(SessionGoldenSetError) as caught:
        run_session_recall(golden)
    return str(caught.value)


@pytest.mark.parametrize(
    ("left_out", "cause"),
    [
        (_CRON_RUN, f"{_CRON_RUN} (a stateless cron run's name)"),
        (
            _STACKED,
            f"{_STACKED} (the same conversation as {_DASHBOARD} under stacked 'dashboard_' prefixes",
        ),
    ],
)
def test_the_refusal_names_the_id_the_listing_leaves_out(
    tmp_path: Path, monkeypatch, left_out: str, cause: str
) -> None:
    # Far larger than the set: the window is not what cut the search short.
    monkeypatch.setattr(history, "_SEARCH_SCAN_WINDOW", 5000)
    message = _refusal(_golden(tmp_path, _session(left_out, 2, "nightly report: 3 failing builds")))

    assert message.startswith("search leaves out 1 of 3 sessions whatever its window: ")
    assert cause in message
    assert "search_scan_window" not in message


def test_the_newer_of_two_stacked_ids_keeps_the_listing_row(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(history, "_SEARCH_SCAN_WINDOW", 5000)
    message = _refusal(_golden(tmp_path, _session(_STACKED, 0, "nightly report")))

    # The stacked copy is the newer, so the single-prefix id is the one left out.
    assert (
        f"{_DASHBOARD} (the same conversation as {_STACKED} under stacked 'dashboard_' prefixes"
        in message
    )
    assert f"{_STACKED} (" not in message


def test_each_left_out_id_gets_its_own_cause(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(history, "_SEARCH_SCAN_WINDOW", 5000)
    message = _refusal(
        _golden(
            tmp_path,
            _session(_CRON_RUN, 2, "nightly report"),
            _session(_STACKED, 4, "an older copy"),
        )
    )

    assert message.startswith("search leaves out 2 of 4 sessions whatever its window: ")
    assert f"{_CRON_RUN} (a stateless cron run's name)" in message
    assert (
        f"{_STACKED} (the same conversation as {_DASHBOARD} under stacked 'dashboard_' prefixes"
        in message
    )
    assert "search_scan_window" not in message


@pytest.mark.parametrize("window", [2, 3])
def test_a_window_smaller_than_the_set_is_named_beside_a_left_out_id(
    tmp_path: Path, monkeypatch, window: int
) -> None:
    # Four sessions, three listed: once the cron id is renamed the window must hold
    # all four, whether it cut the listing (2) or only the set (3).
    monkeypatch.setattr(history, "_SEARCH_SCAN_WINDOW", window)
    message = _refusal(
        _golden(tmp_path, _session(_CRON_RUN, 2, "nightly report"), _session("standup", 4, "notes"))
    )

    assert f"{_CRON_RUN} (a stateless cron run's name)" in message
    assert message.endswith(
        f"; the scan window ({window}) is also smaller than the set: raise "
        "session.search_scan_window to at least 4"
    )


def test_renaming_as_told_with_the_window_raised_as_told_scores(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(history, "_SEARCH_SCAN_WINDOW", 2)
    _refusal(
        _golden(tmp_path, _session(_CRON_RUN, 2, "nightly report"), _session("standup", 4, "notes"))
    )

    monkeypatch.setattr(history, "_SEARCH_SCAN_WINDOW", 4)
    report = run_session_recall(
        _golden(tmp_path, _session("nightly", 2, "nightly report"), _session("standup", 4, "notes"))
    )

    assert report.results[0].ranked_session_ids == (_DASHBOARD,)


def test_a_window_smaller_than_the_set_still_names_the_window(tmp_path: Path, monkeypatch) -> None:
    """The kind the fix leaves alone: a true window cut keeps its message word for word."""
    monkeypatch.setattr(history, "_SEARCH_SCAN_WINDOW", 2)

    message = _refusal(_golden(tmp_path, _session("standup", 2, "standup notes")))

    assert message == (
        "search read 2 of 3 sessions; raise session.search_scan_window to at least the set's size"
    )


def test_ids_the_listing_keeps_are_scored(tmp_path: Path) -> None:
    """A persistent cron id and a lone stacked id are listed, so the run scores."""
    golden = _golden(
        tmp_path,
        _session("cron_3f9a1c2e", 2, "nightly report: 3 failing builds"),
        _session("dashboard_dashboard_other-1", 4, "an unrelated chat"),
    )

    report = run_session_recall(golden)

    assert report.results[0].ranked_session_ids == (_DASHBOARD,)
