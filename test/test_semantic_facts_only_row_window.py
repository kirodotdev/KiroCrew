"""The task-facts block keeps the facts that fit, however many preferences outrank them.

``get_semantic_context(facts_only=True)`` builds the ``[Task facts]`` block of the
startup activity context. ``pref.*`` rows are served whole by the preferences block,
so this block drops them. The ranked candidate list holds both kinds and is cut to
``max(cap // 15, 20)`` rows. When the cut is taken before the ``pref.*`` rows are
dropped, preferences that rank above the facts fill the window, and facts that match
the request and fit the cap are never shown.

Keyword scoring only (no embedder), so the ranking is the same on every platform.
"""

from __future__ import annotations

import pytest
from member_memory_helpers import env  # noqa: F401  (fixture)

from kiro_crew.context_assembly import budget

_QUERY = "deploy tests with pytest before release"
_CAP = budget._SEMANTIC_MEMORY_CAP  # caps.semantic at the reference window
_WINDOW = max(_CAP // 15, 20)  # the row window get_semantic_context cuts its ranked list to


def _set(store, key: str, value: str, **kwargs) -> None:
    assert store.set_semantic(key, value, 0.9, "user_explicit", **kwargs) is None


def _write(store, prefs: int) -> None:
    # Facts that share most query words: admitted, ranked below the preferences.
    for i in range(3):
        _set(store, f"project.deploy.fact_{i}", f"deploy the release with pytest on cluster {i}")
    # Preferences that share every query word: each outranks every fact. A
    # request-free read lists them first too: V1 lists the newest rows first,
    # and V2 orders its unscored rows by key.
    for i in range(prefs):
        _set(
            store,
            f"pref.testing.rule_{i:03d}",
            f"run the deploy tests with pytest before release {i}",
        )


def _shown_facts(block: str) -> list[str]:
    return [line for line in block.splitlines() if line.startswith("project.deploy.fact_")]


@pytest.mark.parametrize("rule", ["off", "enforce"])
@pytest.mark.parametrize("name", ["", "member-alice"])
def test_facts_that_fit_are_shown_behind_a_full_window_of_preferences(
    env, name, rule  # noqa: F811
) -> None:
    store = env.tiers[name]
    _write(store, prefs=_WINDOW + 1)

    block = store.get_semantic_context(_QUERY, cap=_CAP, facts_only=True, relevance_rule=rule)

    # Three short facts, far under the cap.
    assert len(_shown_facts(block)) == 3, block
    assert block.startswith("[Task facts")
    assert "pref." not in block


@pytest.mark.parametrize("name", ["", "member-alice"])
def test_a_request_free_block_keeps_the_facts_behind_newer_preferences(
    env, name  # noqa: F811
) -> None:
    store = env.tiers[name]
    _write(store, prefs=_WINDOW + 1)

    block = store.get_semantic_context("", cap=_CAP, facts_only=True)

    assert len(_shown_facts(block)) == 3, block
    assert "pref." not in block


@pytest.mark.parametrize("facts_only", [True, False])
def test_a_request_free_block_keeps_the_current_fact_behind_newer_closed_ones(
    env, facts_only  # noqa: F811
) -> None:
    """A fact whose validity window has closed is never shown, so it takes no slot."""
    store = env.tiers[""]
    _set(store, "project.deploy.target", "the staging cluster")
    closed = {"valid_until": "2000-01-01"}
    for i in range(_WINDOW + 1):
        _set(store, f"project.deploy.old_{i:03d}", f"cluster {i}", metadata=closed)

    scans = store.read_counters()["semantic_full_scans"]
    block = store.get_semantic_context("", cap=_CAP, facts_only=facts_only)

    assert "project.deploy.target: the staging cluster" in block, block
    assert "project.deploy.old_" not in block
    # Closed rows filled the bounded first read, so the rest was read once, as a scan.
    assert store.read_counters()["semantic_full_scans"] - scans == 1


@pytest.mark.parametrize("query", [_QUERY, ""], ids=["ranked", "request-free"])
def test_a_short_fact_is_shown_behind_a_full_window_of_oversized_ones(
    env, query  # noqa: F811
) -> None:
    """A fact line longer than the whole cap is never shown, so it takes no slot."""
    store = env.tiers[""]
    fact = "deploy the release with pytest on cluster 0"
    _set(store, "project.deploy.target", fact)
    # Owner-written notes past the cap, ranked and dated above the short fact, and
    # sorted above it on a tied timestamp too ("note_" before "target").
    oversized = ("run the deploy tests with pytest before release " * 60)[: _CAP + 100]
    for i in range(_WINDOW + 1):
        _set(store, f"project.deploy.note_{i:03d}", f"{i} {oversized}")

    block = store.get_semantic_context(query, cap=_CAP, facts_only=True)

    assert f"project.deploy.target: {fact}" in block, block[:200]


def test_a_fact_closed_while_the_block_is_built_gives_its_slot_to_the_next(
    env, monkeypatch  # noqa: F811
) -> None:
    """A ranked fact found ineligible when its line is built takes no slot of the window."""
    store = env.tiers[""]
    window = max(300 // 15, 20)  # get_semantic_context's row window at this cap
    # Every line here fits, and the window's worth of them fills a 300-character cap.
    assert window * len("project.f00: v\n") <= 300 + 1
    for i in range(window + 1):
        _set(store, f"project.f{i:02d}", "v")
    # Ranked first (every row ties, the oldest leads), then closed before it renders.
    closed = "project.f00"
    eligible = store._eligible_rows
    monkeypatch.setattr(
        store,
        "_eligible_rows",
        lambda rows, kind, *, whole_population=False: [
            r for r in eligible(rows, kind, whole_population=whole_population) if r["key"] != closed
        ],
    )

    block = store.get_semantic_context("project", cap=300, facts_only=True)

    assert len([line for line in block.splitlines() if line.startswith("project.f")]) == window
    assert f"{closed}: v" not in block


def test_a_request_free_block_judges_each_fact_once(env, monkeypatch) -> None:  # noqa: F811
    """One judgement per fact: one that closes after it was judged leaves no slot empty."""
    store = env.tiers[""]
    window = max(300 // 15, 20)  # get_semantic_context's row window at this cap
    for i in range(window + 1):
        _set(store, f"project.f{i:02d}", "v")
    eligible = store._eligible_rows
    judged: list[str] = []

    def closes_once_judged(rows, kind, *, whole_population=False):
        rows = eligible(rows, kind, whole_population=whole_population)
        if judged:
            return [r for r in rows if r["key"] != judged[0]]
        judged.append(rows[0]["key"])
        return rows

    monkeypatch.setattr(store, "_eligible_rows", closes_once_judged)

    block = store.get_semantic_context("", cap=300, facts_only=True)

    assert len([line for line in block.splitlines() if line.startswith("project.f")]) == window


def test_the_block_is_unchanged_when_preferences_leave_room(env) -> None:  # noqa: F811
    """Control: with fewer preferences than the window, the same three facts show."""
    store = env.tiers[""]
    _write(store, prefs=10)

    block = store.get_semantic_context(_QUERY, cap=_CAP, facts_only=True)

    assert len(_shown_facts(block)) == 3, block
    without = store.get_semantic_context(_QUERY, cap=_CAP)
    assert "pref.testing.rule_000" in without
