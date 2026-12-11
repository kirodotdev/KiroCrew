"""A restarted session's reading is the newest entry in the session memo.

``ContextBuilder._session_reading`` keeps one reading per session in a memo bounded at
``_CAP_FIGURE_SESSIONS`` and drops the oldest entry when a new session arrives at the
bound. A session start (``refresh=True``) on a key already held replaces that reading, so
the replacement is the most recent one and the next newcomer drops a different session.
"""

from __future__ import annotations

import itertools

import pytest

from kiro_crew.context import ContextBuilder

_BOUND = ContextBuilder._CAP_FIGURE_SESSIONS


@pytest.fixture
def builder() -> ContextBuilder:
    b = ContextBuilder()
    ticks = itertools.count(1)
    # Each live reading differs from the one before it, as host load does.
    b._live_cap_figure = lambda: f"reading-{next(ticks)}"
    return b


def _fill(b: ContextBuilder) -> None:
    for i in range(_BOUND):
        b._session_cap_figure(f"s{i}", refresh=True)
    assert len(b._cap_figures) == _BOUND


def _held(b: ContextBuilder, session: str) -> bool:
    return b._cap_memo_key(session) in b._cap_figures


def test_restarted_session_survives_the_next_newcomer(builder: ContextBuilder) -> None:
    _fill(builder)

    restarted = builder._session_cap_figure("s0", refresh=True)
    builder._session_cap_figure("newcomer", refresh=True)

    assert builder._session_cap_figure("s0", refresh=False) == restarted
    assert len(builder._cap_figures) == _BOUND


def test_oldest_untouched_session_is_the_one_evicted_after_a_restart(
    builder: ContextBuilder,
) -> None:
    _fill(builder)

    builder._session_cap_figure("s0", refresh=True)
    builder._session_cap_figure("newcomer", refresh=True)

    assert not _held(builder, "s1")
    assert _held(builder, "s0")
    assert _held(builder, "s2")
    assert _held(builder, "newcomer")


def test_restart_below_the_bound_replaces_the_reading_without_evicting(
    builder: ContextBuilder,
) -> None:
    for i in range(3):
        builder._session_cap_figure(f"s{i}", refresh=True)

    restarted = builder._session_cap_figure("s0", refresh=True)

    assert restarted == "reading-4"
    assert builder._session_cap_figure("s0", refresh=False) == restarted
    assert len(builder._cap_figures) == 3


def test_without_a_restart_the_first_session_is_the_one_evicted(builder: ContextBuilder) -> None:
    _fill(builder)

    builder._session_cap_figure("newcomer", refresh=True)

    assert not _held(builder, "s0")
    assert _held(builder, "s1")
    assert _held(builder, "newcomer")
    assert len(builder._cap_figures) == _BOUND


def test_restarted_middle_session_outlives_the_sessions_started_before_it(
    builder: ContextBuilder,
) -> None:
    _fill(builder)

    restarted = builder._session_cap_figure("s5", refresh=True)
    # A restart of a held session evicts nobody, even at the bound.
    assert _held(builder, "s0")
    assert len(builder._cap_figures) == _BOUND

    for i in range(6):
        builder._session_cap_figure(f"newcomer{i}", refresh=True)

    assert builder._session_cap_figure("s5", refresh=False) == restarted
    assert not _held(builder, "s6")
    assert _held(builder, "s7")
