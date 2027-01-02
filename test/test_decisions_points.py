"""Skill selection: candidate eligibility, exact answers and bounded fallback.

Also the three things a sampled turn now carries beside the menu: the prior turns
inside their char budget, the rounds a menu too large for one request is split
into, and the outcome row that holds BOTH arms (word overlap and Jev) with the
agreement and the body characters the difference saves.

The context-assembly integration lives in test_decisions_integration.py.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import math
import threading
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from kiro_crew import credential_patterns as _cred
from kiro_crew import decisions as core
from kiro_crew.config.sections import DECISION_PROVIDER_ENDPOINT_DEFAULT
from kiro_crew.decisions import local_models
from kiro_crew.decisions.points import MAX_KEY_CHARS, as_text
from kiro_crew.decisions.points import skills_select as sel
from kiro_crew.decisions.types import Answer
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import default_timeout, wait_until


class _FakeLoader:
    """The SkillsLoader members the selector reads, plus the two it measures with."""

    def __init__(self, rows, meta, *, cap=3, scoped=(), bodies=None):
        self._rows = list(rows)
        self._meta = {str(Path(key)): value for key, value in meta.items()}
        self._cap = cap
        self._scoped = set(scoped)
        self._bodies = dict(bodies or {})
        self.sized = []
        self.seen_project = "unset"

    def load_visible_skill(self, name, project_dir=None):
        self.sized.append(name)
        return self._bodies.get(name)

    def strip_frontmatter(self, content):
        return content

    def _iter_visible(self, project_dir=None):
        self.seen_project = project_dir
        return [(name, Path(path), within) for name, path, within in self._rows]

    def _cached_frontmatter(self, path, mtime=None, *, within=None):
        return self._meta[str(path)]

    def _repo_scope_satisfied(self, scope, project_dir=None):
        return scope in self._scoped

    def _max_triggered_now(self):
        return self._cap


def _loader(*entries, cap=3, scoped=(), bodies=None):
    rows = []
    meta = {}
    for name, frontmatter in entries:
        path = f"/s/{name or 'blank'}"
        rows.append((name, path, None))
        meta[path] = frontmatter
    return _FakeLoader(rows, meta, cap=cap, scoped=scoped, bodies=bodies)


def _write_skill(root, name, *, triggers="zebra", always=None, description="d", repo_scope=None):
    directory = root / name
    directory.mkdir(parents=True)
    frontmatter = f"---\nname: {name}\ndescription: {description}\n"
    if triggers is not None:
        frontmatter += f"triggers: {triggers}\n"
    if always is not None:
        frontmatter += f"always: {always}\n"
    if repo_scope is not None:
        frontmatter += f"repo_scope: {repo_scope}\n"
    (directory / "SKILL.md").write_text(frontmatter + "---\nbody", encoding="utf-8")


def test_a_skill_below_the_overlap_threshold_is_still_offered():
    loader = _loader(
        ("build", {"triggers": "build, compile", "description": "build system"}),
        ("review", {"triggers": "code review", "description": "reviews"}),
    )
    rows = sel.candidates_from_loader(loader, "please review this code", "/proj")
    assert rows == [
        {"key": "review", "description": "reviews"},
        {"key": "build", "description": "build system"},
    ], "both offered, best-scoring first"
    assert loader.seen_project == "/proj", "enumeration must be project-aware"


def test_the_menu_keeps_every_restriction_the_baseline_applies():
    loader = _loader(
        ("matcher", {"triggers": "zebra", "description": "eligible"}),
        ("pinned", {"triggers": "zebra", "always": "true"}),
        ("manual", {"triggers": "   "}),
        ("nofield", {"description": "no triggers key at all"}),
        ("vetoed", {"triggers": "zebra, !giraffe"}),
        ("elsewhere", {"triggers": "zebra", "repo_scope": "src/other"}),
        ("", {"triggers": "zebra"}),
        ("k" * (MAX_KEY_CHARS + 1), {"triggers": "zebra"}),
    )
    rows = sel.candidates_from_loader(loader, "zebra and giraffe please", None)
    assert [row["key"] for row in rows] == ["matcher"]


def test_a_skill_the_turn_cannot_use_is_neither_offered_nor_in_the_baseline():
    """``unusable`` is the matcher's own gate (a feature that is off for the
    session), so the menu and the baseline arm skip exactly what it skips."""
    loader = _loader(("gated", {"triggers": "zebra"}), ("matcher", {"triggers": "zebra"}))
    baseline: list[str] = []
    rows = sel.candidates_from_loader(
        loader, "zebra", None, baseline_out=baseline, unusable=("gated",)
    )
    assert [row["key"] for row in rows] == ["matcher"]
    assert baseline == ["matcher"]


def test_a_worker_list_limits_both_the_menu_and_baseline():
    loader = _loader(
        ("alpha", {"triggers": "zebra", "description": "first"}),
        ("beta", {"triggers": "zebra", "description": "second"}),
        ("quiet", {"triggers": "unrelated", "description": "third"}),
    )
    baseline: list[str] = []

    rows = sel.candidates_from_loader(loader, "zebra", None, baseline_out=baseline, only=("beta",))

    assert rows == [{"key": "beta", "description": "second"}]
    assert baseline == ["beta"]


def test_a_repo_scope_the_loader_accepts_is_offered():
    loader = _loader(
        ("scoped", {"triggers": "zebra", "repo_scope": "src/kiro_crew"}),
        scoped={"src/kiro_crew"},
    )
    assert [row["key"] for row in sel.candidates_from_loader(loader, "zebra", "/proj")] == [
        "scoped"
    ]


def test_a_failing_repo_scope_gate_reads_as_not_satisfied():
    class _BadGate(_FakeLoader):
        def _repo_scope_satisfied(self, scope, project_dir=None):
            raise RuntimeError("gate exploded")

    loader = _BadGate(
        rows=[("scoped", "/s/scoped", None)],
        meta={"/s/scoped": {"triggers": "zebra", "repo_scope": "src/x"}},
    )
    assert sel.candidates_from_loader(loader, "zebra", "/proj") == []


def test_an_over_long_key_is_dropped_rather_than_truncated():
    huge = "k" * (MAX_KEY_CHARS * 3)
    loader = _loader((huge, {"triggers": "zebra"}))
    assert sel.candidates_from_loader(loader, "zebra", None) == []
    state = sel.build_state("zebra", [{"key": huge, "description": "d"}])
    assert state["candidates"] == [], "the state builder drops it too, and never trims it"


def test_a_row_whose_metadata_cannot_be_read_is_dropped():
    class _BadMeta(_FakeLoader):
        def _cached_frontmatter(self, path, mtime=None, *, within=None):
            raise OSError("gone")

    loader = _BadMeta(rows=[("x", "/s/x", None)], meta={})
    assert sel.candidates_from_loader(loader, "zebra", None) == []


def _rows_in(directory):
    import json

    return [
        json.loads(line)
        for f in sorted(directory.glob("*.jsonl"))
        for line in f.read_text().splitlines()
    ]


@pytest.fixture(autouse=True)
def _generous_append_deadline(monkeypatch):
    """Take the production append deadline off the critical path of these tests.

    Assertions below read rows back off the day-file, so they depend on the real
    writer beating ``platform_log_append._APPEND_TIMEOUT_SECONDS`` -- 0.5s, there to
    stop an observation occupying a caller on lock contention. Worth keeping in
    production and worth not racing in a parallel suite, where losing it surfaces as
    an unexplained assertion about the READER.

    Raised, not removed: a genuinely stuck lock still fails the test.
    """
    from kiro_crew import platform_log_append

    monkeypatch.setattr(platform_log_append, "_APPEND_TIMEOUT_SECONDS", 10.0)


@pytest.fixture
def log_home(tmp_path, monkeypatch):
    from kiro_crew.decisions import log as log_mod

    directory = tmp_path / "home" / "decisions"
    directory.parent.mkdir()
    monkeypatch.setattr(log_mod, "log_dir", lambda: directory)
    return directory


def test_a_failing_enumeration_offers_nothing_and_says_so(log_home):
    """A broken walk must not read as an unsampled session: one error row lands."""

    class _BadIter(_FakeLoader):
        def _iter_visible(self, project_dir=None):
            raise RuntimeError("tree walk failed")

    assert sel.candidates_from_loader(_BadIter([], {}), "zebra", None, session_key="s") == []
    rows = _rows_in(log_home)
    assert [(r["point"], r["error"], r["answers"]) for r in rows] == [
        (sel.POINT, sel.ERROR_CANDIDATES, None)
    ]


def test_every_entry_unreadable_offers_nothing_and_says_so(log_home):
    """The walk worked but the reader failed on every entry: also a broken menu."""

    class _BadMeta(_FakeLoader):
        def _cached_frontmatter(self, path, mtime=None, *, within=None):
            raise OSError("gone")

    loader = _BadMeta(rows=[("x", "/s/x", None), ("y", "/s/y", None)], meta={})
    assert sel.candidates_from_loader(loader, "zebra", None, session_key="s") == []
    assert [r["error"] for r in _rows_in(log_home)] == [sel.ERROR_CANDIDATES]


def test_an_empty_tree_offers_nothing_quietly(log_home):
    """No skills installed is a real state, not a failure: no row."""
    assert sel.candidates_from_loader(_FakeLoader([], {}), "zebra", None, session_key="s") == []
    assert _rows_in(log_home) == []


def test_the_menu_is_capped_and_ordered_deterministically():
    scoring = [f"m{index:02d}" for index in range(60)]
    quiet = [f"z{index:02d}" for index in range(60)]
    entries = []
    for match, other in zip(scoring, quiet):
        entries.append((match, {"triggers": "zebra"}))
        entries.append((other, {"triggers": "nothing here"}))
    rows = sel.candidates_from_loader(_loader(*entries), "zebra", None)
    expected = scoring + quiet[: sel.MAX_CANDIDATES - len(scoring)]
    assert [row["key"] for row in rows] == expected
    assert len(rows) == sel.MAX_CANDIDATES


def test_the_state_bounds_the_prose_it_sends():
    rows = sel.screen_candidates([{"key": "build", "description": "d " * 250}])
    state = sel.build_state("x " * 2500, rows)
    assert len(state["message"]) == sel.MAX_MESSAGE_CHARS
    cut = ("d " * 250)[: sel.MAX_DESCRIPTION_CHARS - 1] + "\u2026"
    assert state["candidates"] == [{"key": "build"}]
    (question,) = sel.build_questions(rows)
    assert question.criteria == {"build": cut, sel.NONE_OPTION: sel.NONE_CRITERION}


def test_the_menu_hands_each_description_whole_to_the_screen_that_cuts_it():
    """The screen cuts where no key is halved, so the key the cap would halve is not sent."""
    description = "w " * 95 + "sk-" + "a" * 32
    rows = sel.candidates_from_loader(
        _loader(("k", {"triggers": "zebra", "description": description})), "zebra", None
    )
    assert rows == [{"key": "k", "description": description}]
    assert sel.screen_candidates(rows) == [{"key": "k", "description": "w " * 95 + "\u2026"}]


def test_the_menu_against_the_real_skills_loader(tmp_path):
    from kiro_crew.skills import SkillsLoader

    root = tmp_path / "skills"
    _write_skill(root, "matcher", triggers="zebra, giraffe", description="animal work")
    _write_skill(root, "unrelated", triggers="quarterly invoice", description="billing")
    _write_skill(root, "pinned", triggers="zebra", always="true")
    _write_skill(root, "manual", triggers=None, description="no triggers at all")
    loader = SkillsLoader(skills_path=root, install_builtins=False)
    loader._max_triggered = 3
    rows = sel.candidates_from_loader(loader, "zebra please")
    assert [row["key"] for row in rows] == ["matcher", "unrelated"]
    assert loader.get_triggered_skills("zebra please") == ["matcher"]


def _answers(value):
    return {"pick": Answer(id="pick", value=value, p=0.9, confidence=None)}


def test_the_none_option_can_never_be_a_skill_key(tmp_path):
    """A skill may be called anything a directory can be called -- so the sentinel
    must be a name no directory can have, or picking that skill would read as
    declining to pick one."""
    from kiro_crew.skills import SkillsLoader

    assert sel.NONE_OPTION.startswith("/")
    assert not SkillsLoader._safe_name(sel.NONE_OPTION)
    # And the old, merely unusual spelling IS a legal skill name.
    assert SkillsLoader._safe_name("(no skill applies)")
    loader = _loader(("(no skill applies)", {"triggers": "review"}))
    candidates = sel.candidates_from_loader(loader, "review", None)
    keys = [c["key"] for c in candidates]
    assert "(no skill applies)" in keys
    assert sel.read_answer(_answers("(no skill applies)"), keys) == ["(no skill applies)"]
    assert sel.read_answer(_answers(sel.NONE_OPTION), keys) == []


@pytest.mark.parametrize(
    "answers,expected",
    [
        (_answers("review"), ["review"]),
        (_answers(sel.NONE_OPTION), []),
        (_answers("rev"), None),
        (_answers("review "), None),
        (_answers("build"), None),
        (_answers(None), None),
        (_answers(1.0), None),
        ({}, None),
        (None, None),
        ({"pick": "review"}, None),
        ({"other": Answer(id="other", value="review", p=0.9)}, None),
    ],
)
def test_only_an_exact_offered_key_is_admitted(answers, expected):
    assert sel.read_answer(answers, ["review", "tests"]) == expected


@pytest.mark.asyncio
async def test_select_skills_asks_one_question_over_the_menu(monkeypatch):
    spy = AsyncMock(return_value=_answers("review"))
    monkeypatch.setattr(core, "decide", spy)
    picked = await sel.select_skills(
        "review this",
        [{"key": "review", "description": "reviews"}, {"key": "tests", "description": "tests"}],
        session_key="chat-1",
    )
    assert picked == ["review"]
    point, state, questions = spy.await_args.args
    assert point == "skills.select"
    assert state["message"] == "review this"
    assert [question.id for question in questions] == ["pick"]
    assert questions[0].options == ["review", "tests", sel.NONE_OPTION]
    assert spy.await_args.kwargs["session_key"] == "chat-1"
    extra = spy.await_args.kwargs["extra"]
    assert extra["candidates"] == 2
    assert extra["history_chars"] == 0 and extra["truncated"] == 0
    assert extra["message_chars"] == len("review this"), "the excerpt's own length"
    assert "round" not in extra and "batches" not in extra
    assert isinstance(extra["turn_id"], str) and extra["turn_id"]


@pytest.mark.parametrize(
    "typed, expected",
    [
        (0, 0),
        (12, 12),
        (sel.MAX_MESSAGE_CHARS, sel.MAX_MESSAGE_CHARS),
        (sel.MAX_MESSAGE_CHARS * 3, sel.MAX_MESSAGE_CHARS),
    ],
    ids=["empty", "short", "at the cap", "over the cap"],
)
def test_message_chars_counts_what_was_sent_and_not_what_was_typed(typed, expected):
    """The strip's egress number is the EXCERPT's length, so the cap is visible.

    Parametrised on the LENGTH and not on the string: pytest bakes a parameter
    value into the node id, and a multi-kB id is exported as an environment
    variable on Windows.
    """
    text = ("x " * typed)[:typed]
    assert sel.message_chars(text) == expected
    assert len(sel.message_excerpt(text)) == expected


def test_message_chars_reads_a_missing_message_as_nothing_sent():
    """``None`` is what an unpopulated caller passes, and it sent no characters."""
    assert sel.message_chars(None) == 0


def test_the_excerpt_the_request_carries_is_the_one_message_chars_measures():
    """One function for both, so the count on the record cannot overstate egress.

    Measured through ``build_state_rows``, which is what assembles the request: a
    second cap written beside this one could drift, and the reader of the strip
    would be told more characters left than actually did.
    """
    text = "y " * (sel.MAX_MESSAGE_CHARS // 2 + 250)
    state = sel.build_state_rows(text, [{"key": "k", "description": "d"}], [])
    assert len(state["message"]) == sel.message_chars(text) == sel.MAX_MESSAGE_CHARS


@pytest.mark.asyncio
async def test_select_skills_does_not_ask_about_an_empty_menu(monkeypatch):
    spy = AsyncMock(return_value=_answers("review"))
    monkeypatch.setattr(core, "decide", spy)
    assert await sel.select_skills("hi", [], session_key="s") is None
    spy.assert_not_awaited()


@pytest.fixture
def bg_loop():
    """Run the target loop off the test thread, with a bounded startup wait."""
    loop = asyncio.new_event_loop()
    ready = threading.Event()
    loop.call_soon(ready.set)
    thread = threading.Thread(target=loop.run_forever, name="skills-select-test-loop", daemon=True)
    thread.start()
    try:
        assert ready.wait(10), "background loop did not start"
        yield loop
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=10)
        assert not thread.is_alive(), "background loop did not stop"
        loop.close()


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setattr(core, "is_enabled", lambda *args, **kwargs: True)
    monkeypatch.setattr(core, "timeout_secs", lambda *args, **kwargs: 0.0)
    monkeypatch.setattr(sel, "WAIT_MARGIN_SECS", 0.0)
    # Only a hang runs into this: the answer comes as soon as the loop's thread runs. A
    # test that waits for the expiry sets its own.
    for bound in ("MIN_WAIT_SECS", "MAX_WAIT_SECS"):
        monkeypatch.setattr(sel, bound, default_timeout())


def test_a_pick_is_returned_to_the_caller(bg_loop, enabled, monkeypatch):
    monkeypatch.setattr(core, "decide", AsyncMock(return_value=_answers("review")))
    loader = _loader(("review", {"triggers": "code review"}))
    picked = sel.selected_skills(loader, "review this code", None, session_key="s", loop=bg_loop)
    assert picked == ["review"]


def test_the_oracle_is_never_offered_a_skill_the_turn_cannot_use(bg_loop, enabled, monkeypatch):
    spy = AsyncMock(return_value=_answers(sel.NONE_OPTION))
    monkeypatch.setattr(core, "decide", spy)
    loader = _loader(("gated", {"triggers": "zebra"}), ("matcher", {"triggers": "zebra"}))
    picked = sel.selected_skills(
        loader, "zebra", None, session_key="s", loop=bg_loop, unusable=("gated",)
    )
    assert picked == []
    _point, _state, questions = spy.await_args.args
    assert questions[0].options == ["matcher", sel.NONE_OPTION]


def _answers_at(value, p):
    return {"pick": Answer(id="pick", value=value, p=p, confidence=None)}


@pytest.mark.parametrize(
    "p, expected",
    [
        (0.05, None),
        (0.57, None),
        ("just-below-floor", None),
        ("floor", ["review"]),
        (0.85, ["review"]),
    ],
)
def test_a_pick_over_an_empty_baseline_needs_the_floor(bg_loop, enabled, monkeypatch, p, expected):
    """Word overlap matched nothing, so a pick adds a skill the message never asked
    for: below the floor it is dropped and the turn keeps the empty match."""
    if p == "floor":
        p = sel.EMPTY_BASELINE_MIN_P
    elif p == "just-below-floor":
        p = math.nextafter(sel.EMPTY_BASELINE_MIN_P, 0.0)
    monkeypatch.setattr(core, "decide", AsyncMock(return_value=_answers_at("review", p)))
    loader = _loader(("review", {"triggers": "code review"}))
    baseline = []
    sel.candidates_from_loader(loader, "take over all three PRs", baseline_out=baseline)
    assert baseline == []
    picked = sel.selected_skills(
        loader, "take over all three PRs", None, session_key="s", loop=bg_loop
    )
    assert picked == expected


#: A description whose 200-character cut lands ten characters into a vendor key.
_KEY_AT_THE_CUT = "w " * 95 + "sk-" + "a" * 32


def test_a_baseline_skill_whose_description_the_cut_would_halve_stays_on_the_menu(
    bg_loop, enabled, monkeypatch
):
    """The description is cut before the key, so the skill is offered and can be picked."""
    spy = AsyncMock(return_value=_answers("review"))
    monkeypatch.setattr(core, "decide", spy)
    loader = _loader(
        ("review", {"triggers": "code review", "description": _KEY_AT_THE_CUT}),
        ("build", {"triggers": "compile", "description": "d"}),
    )
    picked = sel.selected_skills(loader, "review this code", None, session_key="s", loop=bg_loop)
    assert picked == ["review"]
    _point, state, questions = spy.await_args.args
    assert "sk-" not in str(state) and questions[0].options[0] == "review"


def test_a_low_pick_over_a_matched_baseline_is_still_used(bg_loop, enabled, monkeypatch):
    monkeypatch.setattr(core, "decide", AsyncMock(return_value=_answers_at("build", 0.05)))
    loader = _loader(("review", {"triggers": "code review"}), ("build", {"triggers": "compile"}))
    picked = sel.selected_skills(loader, "review this code", None, session_key="s", loop=bg_loop)
    assert picked == ["build"]


def test_a_held_pick_writes_its_own_row_and_publishes_nothing(
    bg_loop, enabled, log_home, monkeypatch
):
    import sys
    import types

    seen = []
    module = types.ModuleType(sel.OUTCOMES_MODULE)
    module.publish = lambda session_key, outcome: seen.append(outcome)
    monkeypatch.setitem(sys.modules, sel.OUTCOMES_MODULE, module)
    monkeypatch.setattr(core, "decide", AsyncMock(return_value=_answers_at("review", 0.57)))
    loader = _loader(("review", {"triggers": "code review"}))
    picked = sel.selected_skills(
        loader, "take over all three PRs", None, session_key="s", loop=bg_loop
    )
    assert picked is None
    rows = _rows_in(log_home)
    assert [(r["error"], r["p"]) for r in rows] == [(sel.ERROR_BELOW_FLOOR, 0.57)]
    assert rows[0]["turn_id"] and "baseline" not in rows[0]
    assert seen == []


def test_a_refusal_to_pick_is_a_real_empty_selection(bg_loop, enabled, monkeypatch):
    monkeypatch.setattr(core, "decide", AsyncMock(return_value=_answers(sel.NONE_OPTION)))
    loader = _loader(("review", {"triggers": "code review"}))
    assert sel.selected_skills(loader, "review this", None, session_key="s", loop=bg_loop) == []


def test_the_pick_is_capped_by_max_triggered(bg_loop, enabled, monkeypatch):
    monkeypatch.setattr(core, "decide", AsyncMock(return_value=_answers("review")))
    loader = _loader(("review", {"triggers": "code review"}), cap=1)
    assert sel.selected_skills(loader, "review this", None, session_key="s", loop=bg_loop) == [
        "review"
    ]


def test_a_cap_of_zero_means_no_selection_and_no_call(bg_loop, enabled, monkeypatch):
    spy = AsyncMock(return_value=_answers("review"))
    monkeypatch.setattr(core, "decide", spy)
    loader = _loader(("review", {"triggers": "code review"}), cap=0)
    assert sel.selected_skills(loader, "review this", None, session_key="s", loop=bg_loop) is None
    spy.assert_not_awaited()
    assert loader.seen_project == "unset", "the skill tree must not be walked"


def test_an_unreadable_cap_reads_as_zero(bg_loop, enabled, monkeypatch):
    class _BadCap(_FakeLoader):
        def _max_triggered_now(self):
            raise RuntimeError("snapshot exploded")

    spy = AsyncMock(return_value=_answers("review"))
    monkeypatch.setattr(core, "decide", spy)
    loader = _BadCap(
        rows=[("review", "/s/review", None)], meta={"/s/review": {"triggers": "review"}}
    )
    assert sel.selected_skills(loader, "review", None, session_key="s", loop=bg_loop) is None
    spy.assert_not_awaited()


def test_a_disabled_point_walks_nothing_and_asks_nothing(bg_loop, monkeypatch):
    spy = AsyncMock(return_value=_answers("review"))
    monkeypatch.setattr(core, "decide", spy)
    monkeypatch.setattr(core, "is_enabled", lambda *args, **kwargs: False)
    loader = _loader(("review", {"triggers": "code review"}))
    assert sel.selected_skills(loader, "review this", None, session_key="s", loop=bg_loop) is None
    spy.assert_not_awaited()
    assert loader.seen_project == "unset"


def test_an_empty_menu_asks_nothing(bg_loop, enabled, monkeypatch):
    spy = AsyncMock(return_value=_answers("review"))
    monkeypatch.setattr(core, "decide", spy)
    loader = _loader(("pinned", {"triggers": "zebra", "always": "true"}))
    assert sel.selected_skills(loader, "zebra", None, session_key="s", loop=bg_loop) is None
    spy.assert_not_awaited()


def test_a_raising_transport_keeps_the_baseline(bg_loop, enabled, monkeypatch):
    monkeypatch.setattr(core, "decide", AsyncMock(side_effect=RuntimeError("transport died")))
    loader = _loader(("review", {"triggers": "code review"}))
    assert sel.selected_skills(loader, "review this", None, session_key="s", loop=bg_loop) is None


def _record_select_waits(monkeypatch, started, budget=None):
    """Record every timeout ``selected_skills`` hands the wait on its oracle future.

    The point's start deadline reads a ``ManualClock`` installed on
    ``skills_select``, which moves only by the recorded wait, so a loop that runs
    the coroutine late on a loaded host still finds it inside its deadline. Only
    the future of the ``select_skills`` coroutine is instrumented; every other
    submission passes through. Before the wait proceeds, *started* must hold
    (bounded by ``wait_until``'s lost-run fallback), so the abandoned call has
    begun on the loop. A wait above *budget* (the point's floor by
    default), or one with no timeout, is recorded and answered as an expiry at
    once, so that regression fails by name on the recorded value instead of
    being sat out.
    """
    limit = sel.MIN_WAIT_SECS if budget is None else budget
    clock = ManualClock()
    clock.install(monkeypatch, sel)
    waits: list[float | None] = []
    real_submit = asyncio.run_coroutine_threadsafe

    def submit(coro, loop):
        future = real_submit(coro, loop)
        if getattr(getattr(coro, "cr_code", None), "co_name", "") != "select_skills":
            return future
        real_result = future.result

        def result(timeout=None):
            waits.append(timeout)
            wait_until(started, describe=lambda: "the oracle call never started on the loop")
            if timeout is None or timeout > limit + 1e-6:
                raise concurrent.futures.TimeoutError
            try:
                return real_result(timeout)
            finally:
                clock.advance(timeout)

        future.result = result
        return future

    monkeypatch.setattr(asyncio, "run_coroutine_threadsafe", submit)
    return waits


def test_an_expired_budget_cancels_the_call_and_keeps_the_baseline(bg_loop, enabled, monkeypatch):
    """The bounded wait discards late answers and propagates cancellation."""
    observed: dict[str, bool] = {}

    async def _slow(*args, **kwargs):
        observed["started"] = True
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            observed["cancelled"] = True
            raise
        return _answers("review")  # pragma: no cover - the sleep is cancelled

    monkeypatch.setattr(core, "decide", _slow)
    monkeypatch.setattr(sel, "MIN_WAIT_SECS", 0.5)  # flake-ok: this wait has to run out
    waits = _record_select_waits(monkeypatch, lambda: observed.get("started"))
    loader = _loader(("review", {"triggers": "code review"}))
    picked = sel.selected_skills(loader, "review this", None, session_key="s", loop=bg_loop)
    assert picked is None
    # The budget is the 0.5s floor set above, and the caller waits for it exactly once.
    assert waits == [sel.MIN_WAIT_SECS], f"the caller waited {waits}, not its own budget once"
    wait_until(lambda: observed.get("cancelled"), describe=lambda: observed)
    assert observed == {"started": True, "cancelled": True}, "no detached call may survive"


def test_no_loop_means_no_selection(enabled, monkeypatch):
    spy = AsyncMock(return_value=_answers("review"))
    monkeypatch.setattr(core, "decide", spy)
    loader = _loader(("review", {"triggers": "code review"}))
    assert sel.selected_skills(loader, "review", None, session_key="s", loop=None) is None
    spy.assert_not_awaited()


def test_a_closed_loop_means_no_selection(enabled, monkeypatch):
    spy = AsyncMock(return_value=_answers("review"))
    monkeypatch.setattr(core, "decide", spy)
    loop = asyncio.new_event_loop()
    loop.close()
    loader = _loader(("review", {"triggers": "code review"}))
    assert sel.selected_skills(loader, "review", None, session_key="s", loop=loop) is None
    spy.assert_not_awaited()


def test_a_loop_that_is_not_running_means_no_selection(enabled, monkeypatch):
    spy = AsyncMock(return_value=_answers("review"))
    monkeypatch.setattr(core, "decide", spy)
    loop = asyncio.new_event_loop()
    loader = _loader(("review", {"triggers": "code review"}))
    try:
        assert sel.selected_skills(loader, "review", None, session_key="s", loop=loop) is None
    finally:
        loop.close()
    spy.assert_not_awaited()


def test_a_scheduling_failure_closes_the_coroutine(bg_loop, enabled, monkeypatch):
    import inspect

    monkeypatch.setattr(core, "decide", AsyncMock(return_value=_answers("review")))
    created = []

    def _refuse(coro, loop):
        created.append(coro)
        assert inspect.getcoroutinestate(coro) == inspect.CORO_CREATED
        raise RuntimeError("event loop is closed")

    monkeypatch.setattr(asyncio, "run_coroutine_threadsafe", _refuse)
    loader = _loader(("review", {"triggers": "code review"}))
    try:
        assert sel.selected_skills(loader, "review", None, session_key="s", loop=bg_loop) is None
        assert len(created) == 1
        assert inspect.getcoroutinestate(created[0]) == inspect.CORO_CLOSED
    finally:
        for coro in created:
            coro.close()


@pytest.mark.asyncio
async def test_a_caller_on_the_loop_thread_keeps_the_baseline(enabled, monkeypatch):
    spy = AsyncMock(return_value=_answers("review"))
    monkeypatch.setattr(core, "decide", spy)
    loader = _loader(("review", {"triggers": "code review"}))
    picked = sel.selected_skills(
        loader, "review", None, session_key="s", loop=asyncio.get_running_loop()
    )
    assert picked is None
    spy.assert_not_awaited()


@pytest.mark.parametrize(
    "provider_secs,expected",
    [
        (0.0, sel.WAIT_MARGIN_SECS),
        (1.0, 1.0 + sel.WAIT_MARGIN_SECS),
        (3600.0, sel.MAX_WAIT_SECS),
        (float("inf"), sel.MIN_WAIT_SECS),
        (float("nan"), sel.MIN_WAIT_SECS),
        (-5.0, sel.MIN_WAIT_SECS),
    ],
)
def test_the_wait_budget_is_clamped(monkeypatch, provider_secs, expected):
    monkeypatch.setattr(core, "timeout_secs", lambda *args, **kwargs: provider_secs)
    assert sel._wait_budget() == expected


def test_an_unreadable_provider_budget_falls_back_to_the_floor(monkeypatch):
    def _boom(*args, **kwargs):
        raise RuntimeError("no config")

    monkeypatch.setattr(core, "timeout_secs", _boom)
    assert sel._wait_budget() == sel.MIN_WAIT_SECS


# Prior turns: what the budget buys, and what it refuses to carry


def _menu(count, *, description="d" * 8):
    return [{"key": f"s{index}", "description": description} for index in range(count)]


def _turns(*pairs):
    """Transcript rows in ``ConversationLog.recent`` order: oldest first."""
    return [{"role": role, "content": content} for role, content in pairs]


def test_prior_turns_are_sent_newest_first():
    """Newest first because that is the order the budget spends in."""
    rows = sel.build_history(
        _turns(("user", "oldest"), ("assistant", "middle"), ("user", "newest")),
        "now",
        history_budget_chars=1000,
    )
    assert rows == [
        {"role": "user", "text": "newest"},
        {"role": "assistant", "text": "middle"},
        {"role": "user", "text": "oldest"},
    ]


def test_the_budget_stops_the_walk_and_clips_the_last_turn_admitted():
    trace = {}
    rows = sel.build_history(
        _turns(("user", "a " * 25), ("assistant", "b " * 25), ("user", "c " * 25)),
        "now",
        history_budget_chars=60,
        trace=trace,
    )
    assert [row["text"] for row in rows] == ["c " * 25, "b b b b b\u2026"]
    assert trace == {"history_chars": 60, "truncated": 1}, "one clip, and the budget spent exactly"


def test_a_cut_that_ends_short_of_the_budget_still_stops_the_walk():
    """The cut ends before a key, so budget is left, and no older turn is cut as well."""
    trace = {}
    rows = sel.build_history(
        _turns(("user", "older " * 10), ("assistant", "b " * 5 + "x" * 80)),
        "now",
        history_budget_chars=60,
        trace=trace,
    )
    assert [row["text"] for row in rows] == ["b " * 5 + "\u2026"]
    assert trace == {"history_chars": 11, "truncated": 1}


def test_an_install_with_no_consented_ceiling_sends_no_prior_turns(monkeypatch):
    """The shipped config asks for a few turns; the keystone decides whether any go.

    An owner who reviewed only the message excerpt and the candidate descriptions
    has a ceiling of 0, and the gate takes the smaller of the two, so this install
    sends the current message alone.
    """
    from kiro_crew.config.sections import DECISION_HISTORY_BUDGET_DEFAULT, DecisionsConfig

    assert DECISION_HISTORY_BUDGET_DEFAULT == 2000
    assert DecisionsConfig().history_budget_chars == 2000
    monkeypatch.setattr(core, "history_budget_chars", lambda *a, **k: 0)
    trace = {}
    assert sel.build_history(_turns(("user", "prior")), "now", trace=trace) == []
    assert trace == {"history_chars": 0, "truncated": 0}


def test_a_budget_of_zero_sends_the_message_alone():
    trace = {}
    assert (
        sel.build_history(_turns(("user", "prior")), "now", history_budget_chars=0, trace=trace)
        == []
    )
    assert trace == {"history_chars": 0, "truncated": 0}


def test_no_reachable_history_is_recorded_as_zero_chars_and_sent_as_nothing():
    """Reachability is answered by the ROW, and the wire carries no empty key.

    ``history_chars`` on the call row distinguishes "no prior turns were
    reachable" from "this build does not send them", so the request does not have
    to: at the shipped default its shape is the one that shipped before prior
    turns existed.
    """
    trace = {}
    assert sel.build_history(None, "now", history_budget_chars=2000, trace=trace) == []
    assert trace == {"history_chars": 0, "truncated": 0}
    state = sel.build_state("now", [{"key": "review", "description": "d"}], None)
    assert "history" not in state, "an empty history is omitted, not sent as []"
    assert set(state) == {"message", "candidates"}


@pytest.mark.parametrize("role", ["tool", "system", "tool_result", "", None])
def test_only_user_and_assistant_text_leaves_the_machine(role):
    """Tool output is the largest and least selective text in a transcript."""
    rows = sel.build_history(
        [{"role": role, "content": "cat /etc/passwd output"}], "now", history_budget_chars=1000
    )
    assert rows == []


def test_the_current_message_is_never_repeated_as_a_prior_turn():
    rows = sel.build_history(
        _turns(("user", "older"), ("user", "review this")), "review this", history_budget_chars=1000
    )
    assert [row["text"] for row in rows] == ["older"]


def test_an_unusable_history_row_is_skipped_not_fatal():
    rows = sel.build_history(
        [
            "not a mapping",
            {"role": "user"},
            {"role": "user", "content": 7},
            {"role": "user", "content": "ok"},
        ],
        "now",
        history_budget_chars=1000,
    )
    assert [row["text"] for row in rows] == ["ok"]


def test_an_absent_payload_coerces_to_empty_rather_than_the_word_none():
    """``None`` must not become the four characters ``None`` on the wire.

    ``as_text`` is the coercion every untyped redaction entry point shares, so this
    branch going missing would put those characters past all of their ``if not
    raw`` early returns at once -- and the word would travel as a memory snippet or
    a tool-argument field instead of the field being dropped.
    """
    assert as_text(None) == ""
    assert as_text("") == ""
    assert as_text(0) == "0", "a falsy non-string still coerces; only None is emptied"
    assert as_text(False) == "False"
    assert as_text({"a": 1}) == str({"a": 1})


def test_a_string_payload_is_returned_as_itself():
    """No re-stringification, so a ``str`` subclass survives the call unchanged."""

    class _Tagged(str):
        pass

    tagged = _Tagged("kept")
    assert as_text(tagged) is tagged
    plain = "plain"
    assert as_text(plain) is plain


def test_the_history_reaches_the_state_the_oracle_is_sent():
    state = sel.build_state(
        "now",
        [{"key": "review", "description": "d"}],
        _turns(("user", "prior turn")),
        history_budget_chars=1000,
    )
    assert state == {
        "message": "now",
        "history": [{"role": "user", "text": "prior turn"}],
        "candidates": [{"key": "review"}],
    }


def test_a_history_source_that_raises_reads_as_no_history(bg_loop, enabled, monkeypatch):
    """A budget above 0 is patched in, or the source is never called and this
    proves nothing: the point skips the read entirely at the default."""
    calls = []

    def _boom():
        calls.append(1)
        raise OSError("transcript unreadable")

    monkeypatch.setattr(core, "history_budget_chars", lambda *a, **k: 2000)
    spy = AsyncMock(return_value=_answers("review"))
    monkeypatch.setattr(core, "decide", spy)
    loader = _loader(("review", {"triggers": "code review"}))
    picked = sel.selected_skills(
        loader, "review this", None, session_key="s", loop=bg_loop, history_source=_boom
    )
    assert calls == [1], "the source really was asked"
    assert picked == ["review"], "prior turns make the question better, not answerable"
    assert "history" not in spy.await_args.args[1]


def test_the_history_source_is_not_called_at_the_shipped_budget(bg_loop, enabled, monkeypatch):
    """At a budget of 0 there is nothing a transcript read could contribute, so a
    sampled turn does not pay for one either."""
    calls = []
    monkeypatch.setattr(core, "history_budget_chars", lambda *a, **k: 0)
    monkeypatch.setattr(core, "decide", AsyncMock(return_value=_answers("review")))
    loader = _loader(("review", {"triggers": "code review"}))

    picked = sel.selected_skills(
        loader,
        "review this",
        None,
        session_key="s",
        loop=bg_loop,
        history_source=lambda: calls.append(1) or [],
    )

    assert picked == ["review"]
    assert calls == [], "the budget is read first, so the transcript is not"


def test_the_history_source_is_not_called_for_an_unsampled_turn(bg_loop, monkeypatch):
    """A transcript read is paid on the sampled turns and nowhere else."""
    calls = []
    monkeypatch.setattr(core, "is_enabled", lambda *args, **kwargs: False)
    loader = _loader(("review", {"triggers": "code review"}))
    assert (
        sel.selected_skills(
            loader,
            "review this",
            None,
            session_key="s",
            loop=bg_loop,
            history_source=lambda: calls.append(1) or [],
        )
        is None
    )
    assert calls == []


# The prior turns are new EGRESS, so the one property that matters about where
# they sit is that the scrub sees them. Samples are derived from the pattern
# source rather than written out: a contiguous key-shaped literal is refused by
# the repo's own secret scanners, correctly, since neither they nor Semgrep can
# tell a test vector from a real leak.
_AWS_KEY = _cred.AWS_KEY_ID_PREFIXES.split("|")[0] + "A2B3C4D5E6F7G8H9"
# ``x`` and not a hex letter: a 40-run of hex is a git object name and is kept.
_EXFIL_URL = "https://collector.example.invalid/x?sess" + "ion=" + "x" * 40


def _state_with_prior_turn(text):
    return sel.build_state(
        "which skill applies?",
        [{"key": "review", "description": "reviews"}],
        [{"role": "assistant", "content": text}],
        history_budget_chars=2000,
    )


@pytest.mark.parametrize("secret", [_AWS_KEY, _EXFIL_URL], ids=["credential", "exfiltration-url"])
def test_a_secret_in_a_prior_turn_refuses_the_whole_request(secret):
    """Prior turns are inside ``state``, which is what the gate renders and scans.

    The placement is the claim: history carried beside the state -- a sibling
    argument, a header -- would be egress the scrub never sees, and this turn's
    own message being clean says nothing about the turn before it.
    """
    from kiro_crew.decisions import gate

    state = _state_with_prior_turn(f"here it is: {secret}")
    assert state["history"], "the turn under test must actually be in the state"
    assert gate.scrub_reason(state, []) in gate.SCRUB_ERRORS


def test_a_clean_prior_turn_is_sent():
    """The refusal above must be the secret, not prior turns being refused wholesale."""
    from kiro_crew.decisions import gate

    assert gate.scrub_reason(_state_with_prior_turn("we were talking about invoices"), []) is None


# One question, whatever the menu size


@pytest.mark.asyncio
async def test_the_whole_menu_is_one_question(monkeypatch):
    """The menu has a ceiling of its own, so there is nothing for a split to do.

    ``MAX_CANDIDATES`` x (``MAX_KEY_CHARS`` + ``MAX_DESCRIPTION_CHARS``) is 31,680
    characters; a request cannot grow past it however large the skill tree is.
    """
    spy = AsyncMock(return_value=_answers("s0"))
    monkeypatch.setattr(core, "decide", spy)
    picked = await sel.select_skills(
        "review this", _menu(sel.MAX_CANDIDATES), session_key="s", history_budget_chars=0
    )
    assert picked == ["s0"]
    assert spy.await_count == 1, "one menu, one question, one answer to reconcile"


@pytest.mark.asyncio
async def test_the_largest_menu_is_a_choice_laya_accepts(monkeypatch):
    """Laya's server refuses a Choice of more than 100 options, so the fullest menu
    plus "none" must stay at 100 or every turn on a large skill tree is a provider
    error there. The fullest menu goes to an endpoint not counted as on this
    machine, which includes a Laya server reached by a name such as ``localhost``."""
    spy = AsyncMock(return_value=_answers("s0"))
    monkeypatch.setattr(core, "decide", spy)
    await sel.select_skills(
        "review this", _menu(sel.MAX_CANDIDATES * 3), session_key="s", history_budget_chars=0
    )
    (question,) = spy.await_args.args[2]
    assert len(question.options) == 100


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("endpoint", "offered"),
    [
        (local_models.endpoint_for(8102), 10),
        (DECISION_PROVIDER_ENDPOINT_DEFAULT, sel.MAX_CANDIDATES),
    ],
    ids=["on-this-machine", "hosted"],
)
async def test_an_endpoint_on_this_machine_is_offered_the_ten_best_skills(
    monkeypatch, endpoint, offered
):
    """A 4B model on the owner's CPU takes longer for every option it reads, so a
    full menu outlasts the wait on every turn there. The menu is sorted best-scoring
    first, so the cut keeps its head; a hosted endpoint keeps the whole menu."""
    from kiro_crew.decisions import gate

    spy = AsyncMock(return_value=_answers("s0"))
    monkeypatch.setattr(core, "decide", spy)
    monkeypatch.setattr(gate, "configured_endpoint", lambda config=None: endpoint)
    await sel.select_skills(
        "review this", _menu(sel.MAX_CANDIDATES * 3), session_key="s", history_budget_chars=0
    )
    (question,) = spy.await_args.args[2]
    assert question.options == [f"s{index}" for index in range(offered)] + [sel.NONE_OPTION]
    assert spy.await_args.kwargs["extra"]["candidates"] == offered


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("endpoint", "count"),
    [
        (local_models.endpoint_for(8102), 1),
        (local_models.endpoint_for(8102), sel.LOCAL_MAX_CANDIDATES),
        (DECISION_PROVIDER_ENDPOINT_DEFAULT, sel.MAX_CANDIDATES),
    ],
    ids=["one-skill-on-this-machine", "full-menu-on-this-machine", "hosted"],
)
async def test_each_description_is_its_options_rubric_and_the_state_names_keys_alone(
    monkeypatch, endpoint, count
):
    from kiro_crew.decisions import gate
    from kiro_crew.decisions.impl_systemone import _to_wire

    spy = AsyncMock(return_value=_answers("s0"))
    monkeypatch.setattr(core, "decide", spy)
    monkeypatch.setattr(gate, "configured_endpoint", lambda config=None: endpoint)
    menu = [{"key": f"s{index}", "description": f"skill {index} does"} for index in range(count)]
    picked = await sel.select_skills("review this", menu, session_key="s", history_budget_chars=0)
    assert picked == ["s0"]
    _point, state, questions = spy.await_args.args
    wire = _to_wire(state, "m", questions)
    assert wire["state"]["candidates"] == [{"key": row["key"]} for row in menu]
    assert "does" not in json.dumps(wire["state"])
    assert wire["questions"]["pick"]["criteria"] == {
        **{row["key"]: row["description"] for row in menu},
        sel.NONE_OPTION: sel.NONE_CRITERION,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("description", ["", "   "], ids=["empty", "blank"])
async def test_a_skill_with_no_description_is_sent_with_no_rubric(monkeypatch, description):
    from kiro_crew.decisions.impl_systemone import _to_wire

    spy = AsyncMock(return_value=_answers("bare"))
    monkeypatch.setattr(core, "decide", spy)
    menu = [{"key": "bare", "description": description}, {"key": "told", "description": "t"}]
    assert await sel.select_skills("hi", menu, session_key="s") == ["bare"]
    _point, state, questions = spy.await_args.args
    criteria = _to_wire(state, "m", questions)["questions"]["pick"]["criteria"]
    assert criteria == {"bare": None, "told": "t", sel.NONE_OPTION: sel.NONE_CRITERION}


def test_the_menu_ceiling_is_a_bound_in_its_own_right():
    """The number that makes a per-request budget unnecessary, pinned as arithmetic."""
    ceiling = sel.MAX_CANDIDATES * (MAX_KEY_CHARS + sel.MAX_DESCRIPTION_CHARS)
    assert ceiling == 31_680
    rows = sel.screen_candidates(
        [
            {"key": "k" * MAX_KEY_CHARS, "description": "d" * sel.MAX_DESCRIPTION_CHARS}
            for _ in range(sel.MAX_CANDIDATES * 3)
        ]
    )
    measured = sum(len(row["key"]) + len(row["description"]) for row in rows)
    assert measured == ceiling, "the screen enforces the ceiling the arithmetic claims"


def test_the_split_menu_vocabulary_is_gone():
    """A helper nothing can reach is not a feature; it is a thing to delete."""
    for name in ("plan_batches", "runoff_menu", "planned_rounds", "menu_chars", "_state_budget"):
        assert not hasattr(sel, name), f"{name} came back"
    assert not hasattr(core, "state_budget_chars")


# Both arms: what word overlap would have injected, beside what Jev picked


def test_the_baseline_arm_is_the_matchers_own_result(tmp_path):
    """Computed from the SAME walk, and equal to what the loader would inject."""
    from kiro_crew.skills import SkillsLoader

    root = tmp_path / "skills"
    _write_skill(root, "matcher", triggers="zebra, giraffe", description="animal work")
    _write_skill(root, "second", triggers="zebra", description="also animals")
    _write_skill(root, "unrelated", triggers="quarterly invoice", description="billing")
    loader = SkillsLoader(skills_path=root, install_builtins=False)
    loader._max_triggered = 3
    baseline = []
    rows = sel.candidates_from_loader(loader, "zebra please", baseline_out=baseline)
    assert baseline == loader.get_triggered_skills("zebra please")
    assert set(baseline) == {"matcher", "second"}
    assert "unrelated" in [row["key"] for row in rows], "the menu is wider than the baseline"


def test_the_baseline_arm_honours_the_same_cap(tmp_path):
    from kiro_crew.skills import SkillsLoader

    root = tmp_path / "skills"
    _write_skill(root, "one", triggers="zebra")
    _write_skill(root, "two", triggers="zebra")
    loader = SkillsLoader(skills_path=root, install_builtins=False)
    loader._max_triggered = 1
    baseline = []
    sel.candidates_from_loader(loader, "zebra", baseline_out=baseline)
    assert baseline == loader.get_triggered_skills("zebra")
    assert len(baseline) == 1


def test_a_skill_the_message_does_not_match_is_offered_but_not_in_the_baseline():
    loader = _loader(
        ("review", {"triggers": "code review", "description": "reviews"}),
        ("build", {"triggers": "compile the binary", "description": "builds"}),
    )
    baseline = []
    rows = sel.candidates_from_loader(loader, "please review this code", baseline_out=baseline)
    assert [row["key"] for row in rows] == ["review", "build"]
    assert baseline == ["review"]


def test_tokens_saved_measures_only_the_difference():
    loader = _loader(
        ("big", {"triggers": "zebra"}),
        ("small", {"triggers": "zebra"}),
        ("shared", {"triggers": "zebra"}),
        bodies={"big": "b" * 4000, "small": "s" * 400, "shared": "x" * 8000},
    )
    saved = sel.tokens_saved(loader, ["big", "shared"], ["small", "shared"], None)
    assert saved == (4000 - 400) // sel.CHARS_PER_TOKEN
    assert loader.sized == ["big", "small"], "a skill both arms chose is never read"


def test_tokens_saved_is_negative_when_the_pick_costs_more():
    loader = _loader(("big", {"triggers": "zebra"}), bodies={"big": "b" * 800})
    assert sel.tokens_saved(loader, [], ["big"], None) == -200


def test_an_unreadable_body_measures_as_nothing():
    class _NoBody(_FakeLoader):
        def load_visible_skill(self, name, project_dir=None):
            raise OSError("gone")

    loader = _NoBody(rows=[], meta={})
    assert sel.tokens_saved(loader, ["a"], [], None) == 0


@pytest.mark.parametrize(
    "baseline,injected,agree",
    [
        (["review"], ["review"], True),
        (["review", "tests"], ["tests", "review"], True),
        (["review"], ["tests"], False),
        (["review"], [], False),
        ([], [], True),
    ],
)
def test_agree_is_set_equality(baseline, injected, agree):
    """Two identical sets in a different order are not a disagreement."""
    outcome = sel.build_outcome(
        _loader(), None, baseline=baseline, injected=injected, trace={"turn_id": "t"}
    )
    assert outcome["agree"] is agree


def test_the_outcome_row_carries_both_arms(bg_loop, enabled, log_home, monkeypatch):
    monkeypatch.setattr(core, "decide", AsyncMock(return_value=_answers("wide")))
    loader = _loader(
        ("narrow", {"triggers": "code review", "description": "the matched one"}),
        ("wide", {"triggers": "unrelated words", "description": "the offered one"}),
        bodies={"narrow": "n" * 2000, "wide": "w" * 400},
    )
    picked = sel.selected_skills(loader, "review this code", None, session_key="s", loop=bg_loop)
    assert picked == ["wide"]
    outcome = [row for row in _rows_in(log_home) if "baseline" in row]
    assert len(outcome) == 1, "one outcome row per turn"
    row = outcome[0]
    assert row["point"] == sel.POINT
    assert row["baseline"] == ["narrow"] and row["jev"] == ["wide"]
    assert row["agree"] is False
    assert row["p"] == 0.9
    assert row["tokens_saved"] == (2000 - 400) // sel.CHARS_PER_TOKEN
    assert row["candidates"] == 2
    assert row["history_chars"] == 0
    assert row["message_chars"] == len("review this code"), "what actually left"
    # No count that is the same on every turn: the menu is one question, and a
    # history clip is a fact about the READ that the call row carries.
    for absent in ("batches", "rounds", "truncated"):
        assert absent not in row, f"{absent} is back on the strip record"
    # The latency is one of the six core fields the log writer stamps, so the
    # strip gets it for free by being the row. A point stamping its own would be
    # a second number to reconcile.
    assert isinstance(row["latency_ms"], int) and row["latency_ms"] >= 0
    assert isinstance(row["turn_id"], str) and row["turn_id"]
    # The leak ratchet stays BROAD. `message_chars` is a length, so it is removed
    # by exact key BEFORE the check rather than by loosening the pattern to fit
    # it: a narrowed pattern would admit a `message_text` field carrying the
    # conversation itself, which is the one thing this assertion exists to catch.
    assert isinstance(row["message_chars"], int), "a length, and only a length"
    without_length = {key: value for key, value in row.items() if key != "message_chars"}
    assert "message" not in json.dumps(without_length), "no conversation text in a row"
    # The ratchet's own teeth, so masking by key cannot quietly become masking by
    # pattern: anything else naming a message still fails the same check.
    assert "message" in json.dumps({**without_length, "message_text": "review this code"})


def test_agreement_is_recorded_as_a_turn_that_saved_nothing(
    bg_loop, enabled, log_home, monkeypatch
):
    monkeypatch.setattr(core, "decide", AsyncMock(return_value=_answers("review")))
    loader = _loader(
        ("review", {"triggers": "code review", "description": "reviews"}),
        bodies={"review": "r" * 4000},
    )
    assert sel.selected_skills(loader, "review this code", None, session_key="s", loop=bg_loop) == [
        "review"
    ]
    row = [row for row in _rows_in(log_home) if "baseline" in row][0]
    assert row["baseline"] == ["review"] and row["jev"] == ["review"]
    assert row["agree"] is True and row["tokens_saved"] == 0
    assert loader.sized == [], "agreement costs no body read at all"


def test_a_refused_turn_writes_no_outcome_row(bg_loop, enabled, log_home, monkeypatch):
    """An ``agree`` against an answer that never arrived compares one arm with nothing."""
    monkeypatch.setattr(core, "decide", AsyncMock(return_value=None))
    loader = _loader(("review", {"triggers": "code review"}))
    assert sel.selected_skills(loader, "review this", None, session_key="s", loop=bg_loop) is None
    assert [row for row in _rows_in(log_home) if "baseline" in row] == []


# The outcome publish hook, which this module only ever reads


def test_the_outcome_is_published_when_the_module_is_importable(monkeypatch):
    import sys
    import types

    seen = []
    module = types.ModuleType(sel.OUTCOMES_MODULE)
    module.publish = lambda session_key, outcome: seen.append((session_key, outcome))
    monkeypatch.setitem(sys.modules, sel.OUTCOMES_MODULE, module)
    row = {"turn_id": "t", "baseline": ["a"], "jev": [], "agree": False}
    assert sel.publish_outcome("chat-1", row) is True
    assert seen == [("chat-1", row)], "the row exactly as it was written"


def test_a_build_without_the_outcomes_module_publishes_nothing(monkeypatch):
    """A ``None`` entry in ``sys.modules`` is what an unimportable module raises as.

    Patching ``builtins.__import__`` would not simulate this, since ``import_module``
    bypasses that hook. The ``pytest.raises`` below proves the setup still raises
    ``ImportError``.
    """
    import importlib
    import sys

    monkeypatch.setitem(sys.modules, sel.OUTCOMES_MODULE, None)
    with pytest.raises(ImportError):
        importlib.import_module(sel.OUTCOMES_MODULE)
    assert sel.publish_outcome("chat-1", {"turn_id": "t"}) is False


def test_a_module_without_a_publisher_is_a_no_op(monkeypatch):
    import sys
    import types

    monkeypatch.setitem(sys.modules, sel.OUTCOMES_MODULE, types.ModuleType(sel.OUTCOMES_MODULE))
    assert sel.publish_outcome("chat-1", {"turn_id": "t"}) is False


def test_a_raising_publisher_cannot_cost_the_turn_its_answer(
    bg_loop, enabled, log_home, monkeypatch
):
    import sys
    import types

    module = types.ModuleType(sel.OUTCOMES_MODULE)

    def _boom(session_key, outcome):
        raise RuntimeError("dashboard down")

    module.publish = _boom
    monkeypatch.setitem(sys.modules, sel.OUTCOMES_MODULE, module)
    monkeypatch.setattr(core, "decide", AsyncMock(return_value=_answers("review")))
    loader = _loader(("review", {"triggers": "code review"}))
    assert sel.selected_skills(loader, "review this", None, session_key="s", loop=bg_loop) == [
        "review"
    ]
    assert [row for row in _rows_in(log_home) if "baseline" in row], "the row still landed"


def test_a_refused_row_is_not_published(bg_loop, enabled, log_home, monkeypatch):
    """A strip whose durable row was refused describes a decision no verdict can
    be filed against, so it does not reach the reply."""
    import sys
    import types

    from kiro_crew.decisions import log as log_mod

    seen = []
    module = types.ModuleType(sel.OUTCOMES_MODULE)
    module.publish = lambda session_key, outcome: seen.append(outcome)
    monkeypatch.setitem(sys.modules, sel.OUTCOMES_MODULE, module)
    monkeypatch.setattr(log_mod, "append", lambda row: False)
    monkeypatch.setattr(core, "decide", AsyncMock(return_value=_answers("review")))
    loader = _loader(("review", {"triggers": "code review"}))

    picked = sel.selected_skills(loader, "review this", None, session_key="s", loop=bg_loop)

    assert picked == ["review"], "the pick is unaffected: the row is an observation"
    assert seen == [], "nothing published without its durable row"


def test_the_published_outcome_is_the_row_that_was_logged(bg_loop, enabled, log_home, monkeypatch):
    import sys
    import types

    seen = []
    module = types.ModuleType(sel.OUTCOMES_MODULE)
    module.publish = lambda session_key, outcome: seen.append((session_key, outcome))
    monkeypatch.setitem(sys.modules, sel.OUTCOMES_MODULE, module)
    monkeypatch.setattr(core, "decide", AsyncMock(return_value=_answers("review")))
    loader = _loader(("review", {"triggers": "code review"}))
    sel.selected_skills(loader, "review this", None, session_key="s", loop=bg_loop)
    logged = [row for row in _rows_in(log_home) if "baseline" in row]
    assert len(seen) == 1
    session_key, published = seen[0]
    assert session_key == "s"
    assert published == logged[0], "one description of one turn, not two"
    assert "ts" in published and "turn_id" in published
