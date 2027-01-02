"""Each decision point trims its request to the prompt a measured local model fits."""

import asyncio
import itertools
import types
from unittest.mock import AsyncMock

import pytest

from kiro_crew import decisions as core
from kiro_crew.decisions import gate, points, prompt_budget, prompt_fit
from kiro_crew.decisions.points import memory_recall as mrecall
from kiro_crew.decisions.points import message_steer as steer
from kiro_crew.decisions.points import model_route as route
from kiro_crew.decisions.points import skills_select as sel
from kiro_crew.decisions.types import Choice
from kiro_crew.testing.synthetic_credentials import github_classic

LOCAL = types.SimpleNamespace(local=True)
HOSTED = types.SimpleNamespace(local=False)
PROVIDER = types.SimpleNamespace(endpoint="http://127.0.0.1:8106/v1/systemone")
MODEL = "strands-decider-2b"

ROOM = 300

HUGE = "a long message about the scheduler " * 400
NON_ASCII = "スケジューラーのタイムゾーン処理を直して " * 400
KEY = github_classic()
KEYS = ("ab " + KEY) * 121


def _no_part_of_a_key(text):
    rest = text.replace(KEY, "")
    return not any(KEY[i : i + 8] in rest for i in range(len(KEY) - 7))


def _measure(per_token_ms, sizes=(400, 400, 400), fixed_ms=0.0):
    for tokens in sizes:
        call = prompt_fit.Call(key=(PROVIDER.endpoint, MODEL), tokens=tokens, alone=True)
        prompt_fit.note_answer(call, fixed_ms + per_token_ms * tokens)


@pytest.fixture
def room(monkeypatch):
    """Set the room every point reads; ``None`` is an unmeasured or hosted model."""

    def _set(value):
        monkeypatch.setattr(prompt_budget, "prompt_room", lambda **kwargs: value)

    _set(ROOM)
    return _set


def _spy(monkeypatch, target, answers=None):
    spy = AsyncMock(return_value=answers)
    monkeypatch.setattr(target, "decide", spy)
    return spy


def _sent(spy):
    args = spy.await_args
    return args.args[1], args.args[2], args.kwargs


def _lane(monkeypatch, spec=LOCAL, timeout_ms=5000):
    cfg = types.SimpleNamespace(
        decisions=types.SimpleNamespace(
            provider=types.SimpleNamespace(
                endpoint=PROVIDER.endpoint, model=MODEL, timeout_ms=timeout_ms
            )  # flake-ok: a config stand-in the wait is rounded against, no wait rides on it
        )
    )
    monkeypatch.setattr(gate, "_snapshot", lambda: cfg)
    monkeypatch.setattr(gate, "_select_spec", lambda lane, provider: spec)
    return cfg


def _a_long_call_after_a_timed_out_probe(monkeypatch, first_wait, second_wait):
    monkeypatch.setattr(prompt_fit, "_clock", lambda: 1000.0)
    _measure(1.0)

    def long():
        return "word " * 8000

    probe = prompt_fit.begin(LOCAL, PROVIDER, MODEL, long, first_wait)
    assert probe.probe is True
    prompt_fit.finish(probe)
    prompt_fit.note_timeout(probe, first_wait, first_wait * 1000)
    return prompt_fit.begin(LOCAL, PROVIDER, MODEL, long, second_wait)


class TestTheRoundedWait:
    @pytest.mark.parametrize(
        "left, timeout_ms, rounded",
        [
            (None, 5000, None),
            (float("inf"), 5000, float("inf")),
            (0.5, 5000, 0.5),
            (1.99, 5000, 1.0),
            (4.37, 5000, 4.0),
            (5.3, 5000, 5.3),
            (5.3, 5500, 5.0),
            (5.7, 5500, 5.7),
        ],
    )
    def test_a_local_wait_under_the_timeout_rounds_down_to_whole_seconds(
        self, monkeypatch, left, timeout_ms, rounded
    ):
        _lane(monkeypatch, timeout_ms=timeout_ms)
        assert prompt_budget.rounded_wait(left) == rounded

    def test_a_hosted_wait_is_not_rounded(self, monkeypatch):
        _lane(monkeypatch, spec=HOSTED)
        assert prompt_budget.rounded_wait(4.37) == 4.37

    @pytest.mark.parametrize("broken", ["snapshot", "select", "spec"])
    def test_a_wait_whose_lane_cannot_be_read_is_not_rounded(self, monkeypatch, broken):
        _lane(monkeypatch, spec=object() if broken == "spec" else LOCAL)
        if broken == "snapshot":
            monkeypatch.setattr(gate, "_snapshot", lambda: None)
        if broken == "select":

            def select(lane, provider):
                raise RuntimeError("no spec")

            monkeypatch.setattr(gate, "_select_spec", select)
        assert prompt_budget.rounded_wait(4.37) == 4.37

    @pytest.mark.parametrize(
        "lefts, budget",
        [
            pytest.param((5.3, 5.4), 5.0, id="under"),
            pytest.param((5.7, 6.0), 5.5, id="past"),
        ],
    )
    def test_waits_under_or_past_a_fractional_timeout_share_one_budget(
        self, monkeypatch, lefts, budget
    ):
        cfg = _lane(
            monkeypatch, timeout_ms=5500
        )  # flake-ok: a config stand-in gate.timeout_secs converts, no wait rides on it
        timeout = gate.timeout_secs(cfg)
        waits = [min(timeout, prompt_budget.rounded_wait(left)) for left in lefts]
        assert _a_long_call_after_a_timed_out_probe(monkeypatch, *waits) is prompt_fit.SKIP
        assert waits == [budget, budget]


class TestTheRoom:
    def test_a_measured_local_model_s_room_is_its_share_of_the_budget_over_its_rate(self):
        _measure(10.0)
        assert prompt_fit.token_room(LOCAL, PROVIDER, MODEL, 5.0) == 375

    def test_a_fixed_cost_is_taken_out_of_the_room_first(self):
        _measure(10.0, sizes=(200, 400, 800), fixed_ms=1000.0)
        assert prompt_fit.token_room(LOCAL, PROVIDER, MODEL, 5.0) == 275

    def test_an_unmeasured_or_hosted_model_has_no_room(self):
        assert prompt_fit.token_room(LOCAL, PROVIDER, MODEL, 5.0) is None
        _measure(10.0)
        assert prompt_fit.token_room(HOSTED, PROVIDER, MODEL, 5.0) is None
        assert prompt_fit.token_room(None, PROVIDER, MODEL, 5.0) is None

    def test_a_small_room_is_raised_to_the_size_a_sample_needs_while_that_fits(self):
        _measure(20.0)
        assert prompt_fit.token_room(LOCAL, PROVIDER, MODEL, 5.0) == prompt_fit.MIN_SAMPLE_TOKENS

    def test_a_budget_the_fixed_cost_alone_spends_leaves_no_room(self):
        _measure(10.0, sizes=(200, 400, 800), fixed_ms=4000.0)
        assert prompt_fit.token_room(LOCAL, PROVIDER, MODEL, 5.0) == 0

    def test_the_gate_s_room_uses_the_wait_the_call_is_bounded_by(self, monkeypatch):
        _measure(10.0)
        monkeypatch.setattr(gate, "_select_spec", lambda lane, provider: LOCAL)
        cfg = types.SimpleNamespace(
            decisions=types.SimpleNamespace(
                provider=types.SimpleNamespace(
                    endpoint=PROVIDER.endpoint, model=MODEL, timeout_ms=5000
                )  # flake-ok: a config stand-in prompt_room does arithmetic on, no wait rides on it
            )
        )
        monkeypatch.setattr(gate, "_decisions_config", lambda config: config.decisions)
        monkeypatch.setattr(gate, "lane_model", lambda config, lane: MODEL)
        assert prompt_budget.prompt_room(config=cfg) == 375
        assert prompt_budget.prompt_room(config=cfg, max_wait_s=4.0) == 300

    def test_the_typical_time_is_the_measured_median(self):
        assert prompt_fit.typical_ms(LOCAL, PROVIDER, MODEL) is None
        _measure(10.0, sizes=(300, 400, 900))
        assert prompt_fit.typical_ms(LOCAL, PROVIDER, MODEL) == 4000.0


class TestFitPrompt:
    @staticmethod
    def _build(sizes):
        built = []

        def build(rung):
            built.append(rung)
            return {"message": "x" * sizes[rung]}, []

        return build, built

    def test_a_long_request_takes_the_first_rung_that_fits(self, room):
        build, built = self._build([4000, 2000, 1000, 400])
        state, _, rung = prompt_budget.fit_prompt(build, 4)
        assert rung == 2
        assert prompt_budget.prompt_size(state, []) <= ROOM
        assert built == [0, 1, 2]

    def test_a_short_request_is_built_once_and_untouched(self, room):
        build, built = self._build([400, 200])
        state, _, rung = prompt_budget.fit_prompt(build, 2)
        assert (state, rung, built) == ({"message": "x" * 400}, 0, [0])

    def test_with_no_room_known_nothing_is_trimmed(self, room):
        room(None)
        build, built = self._build([40000, 10])
        _, _, rung = prompt_budget.fit_prompt(build, 2)
        assert (rung, built) == (0, [0])

    def test_a_request_no_rung_fits_goes_as_its_smallest(self, room):
        build, _ = self._build([40000, 20000, 10000])
        state, _, rung = prompt_budget.fit_prompt(build, 3)
        assert rung == 2 and len(state["message"]) == 10000

    def test_a_rung_that_does_not_build_keeps_the_last_that_did(self, room):
        def build(rung):
            if rung == 2:
                raise ValueError("no such rung")
            return {"message": "x" * (8000 // (rung + 1))}, []

        state, _, rung = prompt_budget.fit_prompt(build, 4)
        assert rung == 1 and len(state["message"]) == 4000

    def test_a_request_no_rung_shortens_goes_as_rung_zero(self, room):
        build, built = self._build([4000, 4000, 4000])
        state, _, rung = prompt_budget.fit_prompt(build, 3)
        assert (rung, len(state["message"]), built) == (0, 4000, [0, 1, 2])

    def test_a_rung_no_smaller_than_the_last_is_passed_over(self, room):
        build, _ = self._build([4000, 2000, 2000, 1000])
        _, _, rung = prompt_budget.fit_prompt(build, 4)
        assert rung == 3

    def test_the_size_counts_a_non_ascii_character_as_a_token(self):
        empty = prompt_budget.prompt_size("", [])
        assert prompt_budget.prompt_size("ab" * 100, []) - empty == 50
        assert prompt_budget.prompt_size("ス" * 100, []) - empty == 100


class TestTrimPlan:
    def test_history_goes_first_then_the_menu_then_the_message(self):
        plan = points.trim_plan(2, 2000, menu=3, menu_floor=1)
        assert plan == [
            (2, 3, 2000),
            (1, 3, 2000),
            (0, 3, 2000),
            (0, 2, 2000),
            (0, 1, 2000),
            (0, 1, 1000),
            (0, 1, 500),
            (0, 1, 250),
        ]

    def test_with_no_history_and_no_menu_only_the_message_is_cut(self):
        assert points.trim_plan(0, 2000) == [(0, 0, 2000), (0, 0, 1000), (0, 0, 500), (0, 0, 250)]

    def test_a_message_under_the_floor_is_never_cut(self):
        assert points.trim_plan(0, 250) == [(0, 0, 250)]
        assert points.trim_plan(0, 120) == [(0, 0, 120)]

    def test_a_message_halving_misses_is_cut_to_the_floor_last(self):
        assert points.trim_plan(0, 300) == [(0, 0, 300), (0, 0, 250)]
        assert points.trim_plan(0, 1100) == [(0, 0, 1100), (0, 0, 550), (0, 0, 275), (0, 0, 250)]

    @pytest.mark.parametrize("chars", [1000, 500, points.MIN_MESSAGE_CHARS])
    def test_a_trimmed_message_keeps_its_end(self, chars):
        sent = points.message_at("log line " * 400 + "fix this", chars, 2000)
        assert sent.startswith("log line") and sent.endswith("fix this")
        assert len(sent) <= chars


def _history(turns, chars=500):
    return [
        {"role": "user" if i % 2 else "assistant", "content": f"turn {i} " + "x" * chars}
        for i in range(turns)
    ]


def _skills(count):
    return [{"key": f"skill-{i}", "description": "does a thing " * 15} for i in range(count)]


class TestSkillsSelect:
    def _select(self, text, *, history=(), menu=10):
        return asyncio.run(
            sel.select_skills(
                text, _skills(menu), session_key="s", history=history, history_budget_chars=4000
            )
        )

    def test_a_long_request_is_trimmed_under_the_room(self, room, monkeypatch):
        spy = _spy(monkeypatch, core)
        self._select(HUGE, history=_history(6))
        state, questions, kwargs = _sent(spy)
        assert prompt_budget.prompt_size(state, questions) <= ROOM
        assert "history" not in state
        assert kwargs["extra"]["prompt_trim"] > 0
        assert kwargs["extra"]["candidates"] == len(state["candidates"])
        assert questions[0].options == [r["key"] for r in state["candidates"]] + [sel.NONE_OPTION]
        assert kwargs["unclipped"] == HUGE

    def test_the_menu_loses_its_lowest_scoring_tail(self, room, monkeypatch):
        room(500)
        spy = _spy(monkeypatch, core)
        self._select("fix the scheduler")
        state, questions, _ = _sent(spy)
        keys = [r["key"] for r in state["candidates"]]
        assert 1 <= len(keys) < 10
        assert keys == [f"skill-{i}" for i in range(len(keys))]
        assert prompt_budget.prompt_size(state, questions) <= 500

    @pytest.mark.parametrize(
        "text, turns, limit, cut",
        [("fix the scheduler", 0, 500, False), (HUGE, 6, ROOM, True)],
        ids=["menu", "menu-history-message"],
    )
    def test_the_request_sent_is_the_one_the_fit_measured(
        self, room, monkeypatch, text, turns, limit, cut
    ):
        room(limit)
        fit = prompt_budget.fit_prompt
        measured = []

        def record(*args, **params):
            measured.append(fit(*args, **params))
            return measured[-1]

        monkeypatch.setattr(prompt_budget, "fit_prompt", record)
        spy = _spy(monkeypatch, core)
        self._select(text, history=_history(turns))
        spy.assert_awaited_once()
        state, questions, kwargs = _sent(spy)
        [(fit_state, fit_questions, rung)] = measured
        assert rung > 0
        assert kwargs["extra"].get("prompt_trim") == rung
        assert len(state["candidates"]) < 10
        if cut:
            assert len(state.get("history", ())) < turns
            assert len(state["message"]) < len(text)
        assert set(questions[0].criteria) == set(questions[0].options)
        assert state == fit_state
        assert questions == fit_questions

    def test_a_short_request_is_untouched(self, room, monkeypatch):
        room(100000)
        spy = _spy(monkeypatch, core)
        self._select("fix the scheduler", history=_history(2, chars=50))
        state, _, kwargs = _sent(spy)
        assert len(state["candidates"]) == 10
        assert len(state["history"]) == 2
        assert "prompt_trim" not in kwargs["extra"]

    def test_an_empty_history_trims_the_menu_and_message_only(self, room, monkeypatch):
        spy = _spy(monkeypatch, core)
        self._select(HUGE, history=[])
        state, questions, _ = _sent(spy)
        assert "history" not in state
        assert points.MIN_MESSAGE_CHARS <= len(state["message"]) < sel.MAX_MESSAGE_CHARS
        assert len(state["candidates"]) == 1
        assert prompt_budget.prompt_size(state, questions) <= ROOM

    def test_non_ascii_text_is_counted_by_character(self, room, monkeypatch):
        room(600)
        spy = _spy(monkeypatch, core)
        self._select(NON_ASCII, menu=1)
        state, questions, _ = _sent(spy)
        assert prompt_budget.prompt_size(state, questions) <= 600
        start, _, end = state["message"].partition(points.MESSAGE_JOIN)
        assert end and NON_ASCII.startswith(start) and NON_ASCII.endswith(end)

    def test_the_room_is_read_for_the_time_left_before_the_deadline(self, monkeypatch):
        waits = []
        monkeypatch.setattr(
            prompt_budget, "prompt_room", lambda **kwargs: waits.append(kwargs["max_wait_s"])
        )
        spy = _spy(monkeypatch, core)
        monkeypatch.setattr(sel, "time", types.SimpleNamespace(monotonic=lambda: 100.0))
        picked = sel.select_skills(
            "fix the scheduler", _skills(2), session_key="s", deadline=103.0
        )  # flake-ok: the clock is faked at 100.0, no wait rides on it
        asyncio.run(picked)
        assert waits == [3.0]
        assert _sent(spy)[2].get("max_wait_s") == 3.0

    def test_the_call_waits_only_what_is_left_when_it_starts(self, monkeypatch):
        spy = _spy(monkeypatch, core)
        clock = itertools.count(100.0, 2.0)
        monkeypatch.setattr(sel, "time", types.SimpleNamespace(monotonic=lambda: next(clock)))
        picked = sel.select_skills(
            "fix the scheduler", _skills(2), session_key="s", deadline=103.0
        )  # flake-ok: the clock is faked and steps 2.0 per read, no wait rides on it
        asyncio.run(picked)
        assert _sent(spy)[2].get("max_wait_s") == 1.0

    def test_a_pick_whose_deadline_passed_while_it_was_built_is_not_sent(self, monkeypatch):
        spy = _spy(monkeypatch, core)
        clock = itertools.count(100.0, 2.0)
        monkeypatch.setattr(sel, "time", types.SimpleNamespace(monotonic=lambda: next(clock)))
        picked = sel.select_skills(
            "fix the scheduler", _skills(2), session_key="s", deadline=101.0
        )  # flake-ok: the clock is faked and steps 2.0 per read, no wait rides on it
        assert asyncio.run(picked) is None
        spy.assert_not_awaited()

    @pytest.mark.parametrize(
        "timeout_ms, deadlines, budget",
        [(5000, (104.37, 104.41), 4.0), (5500, (105.1, 105.4), 5.0)],
    )
    def test_picks_that_start_moments_apart_get_one_budget_and_one_probe(
        self, monkeypatch, timeout_ms, deadlines, budget
    ):
        _lane(monkeypatch, timeout_ms=timeout_ms)
        rooms = []
        monkeypatch.setattr(
            prompt_budget, "prompt_room", lambda **kwargs: rooms.append(kwargs["max_wait_s"])
        )
        monkeypatch.setattr(sel, "time", types.SimpleNamespace(monotonic=lambda: 100.0))
        waits = []
        for deadline in deadlines:
            spy = _spy(monkeypatch, core)
            picked = sel.select_skills(
                "fix the scheduler", _skills(2), session_key="s", deadline=deadline
            )  # flake-ok: the clock is faked at 100.0, no wait rides on it
            asyncio.run(picked)
            waits.append(_sent(spy)[2]["max_wait_s"])
        assert _a_long_call_after_a_timed_out_probe(monkeypatch, *waits) is prompt_fit.SKIP
        assert waits == rooms == [budget, budget]


class TestModelRoute:
    def _route(self, text, history=None):
        return asyncio.run(
            route.routed_model(text, session_key="s", history_source=lambda: history or [])
        )

    def test_one_huge_message_is_cut_to_fit(self, room, monkeypatch):
        monkeypatch.setattr(route, "history_budget", lambda: 0)
        spy = _spy(monkeypatch, core)
        self._route(HUGE)
        state, questions, kwargs = _sent(spy)
        assert prompt_budget.prompt_size(state, questions) <= ROOM
        start, _, end = state["message"].partition(points.MESSAGE_JOIN)
        assert end and HUGE.startswith(start) and HUGE.endswith(end)
        assert kwargs["extra"]["prompt_trim"] > 0

    def test_a_short_message_no_rung_shortens_is_sent_untrimmed(self, room, monkeypatch):
        room(1)
        monkeypatch.setattr(route, "history_budget", lambda: 0)
        spy = _spy(monkeypatch, core)
        self._route("fix the scheduler")
        state, _, kwargs = _sent(spy)
        assert state["message"] == "fix the scheduler"
        assert "prompt_trim" not in kwargs["extra"]

    def test_history_is_dropped_oldest_first(self, room, monkeypatch):
        room(400)
        monkeypatch.setattr(route, "history_budget", lambda: 4000)
        spy = _spy(monkeypatch, core)
        self._route("fix the scheduler", _history(6, chars=200))
        state, questions, kwargs = _sent(spy)
        assert prompt_budget.prompt_size(state, questions) <= 400
        kept = [row["text"] for row in state.get("history", [])]
        assert kept == [f"turn {i} " + "x" * 200 for i in range(5, 5 - len(kept), -1)]
        assert kwargs["extra"]["history_chars"] == sum(len(t) for t in kept)

    def test_a_short_route_is_untouched(self, room, monkeypatch):
        room(100000)
        monkeypatch.setattr(route, "history_budget", lambda: 0)
        spy = _spy(monkeypatch, core)
        self._route("fix the scheduler")
        state, questions, kwargs = _sent(spy)
        assert state == {"message": "fix the scheduler"}
        assert questions == route.questions()
        assert "prompt_trim" not in kwargs["extra"]


class TestMemoryRecall:
    def _rows(self, count):
        return [{"key": f"m{i}", "snippet": "remembered detail " * 12} for i in range(count)]

    def test_snippets_then_the_message_shrink_but_every_candidate_is_asked(self, room, monkeypatch):
        spy = _spy(monkeypatch, mrecall.core)
        asyncio.run(mrecall.keep_decision(HUGE, self._rows(2), session_key="s"))
        state, questions, kwargs = _sent(spy)
        assert prompt_budget.prompt_size(state, questions) <= ROOM
        assert len(state["candidates"]) == 2 and len(questions) == 2
        assert all(len(row["snippet"]) <= mrecall.SNIPPET_RUNGS[0] for row in state["candidates"])
        assert kwargs["extra"]["message_chars"] == len(state["message"])

    def test_a_cut_message_or_snippet_keeps_no_part_of_a_key(self, room, monkeypatch):
        spy = _spy(monkeypatch, mrecall.core)
        rows = [{"key": f"m{i}", "snippet": "ab " * 9 + KEY + " detail" * 30} for i in range(2)]
        asyncio.run(mrecall.keep_decision(KEYS, rows, session_key="s"))
        state, _, kwargs = _sent(spy)
        assert kwargs["extra"]["prompt_trim"]
        assert len(state["message"]) < len(KEYS)
        assert all(len(row["snippet"]) <= mrecall.SNIPPET_RUNGS[0] for row in state["candidates"])
        assert _no_part_of_a_key(state["message"])
        assert all(_no_part_of_a_key(row["snippet"]) for row in state["candidates"])

    def test_the_room_is_read_for_the_time_left_before_the_deadline(self, monkeypatch):
        waits = []
        monkeypatch.setattr(
            prompt_budget, "prompt_room", lambda **kwargs: waits.append(kwargs["max_wait_s"])
        )
        spy = _spy(monkeypatch, mrecall.core)
        monkeypatch.setattr(mrecall, "time", types.SimpleNamespace(monotonic=lambda: 100.0))
        kept = mrecall.keep_decision(
            "what port", self._rows(1), deadline=103.0
        )  # flake-ok: the clock is faked at 100.0, no wait rides on it
        asyncio.run(kept)
        assert waits == [3.0]
        assert _sent(spy)[2].get("max_wait_s") == 3.0

    def test_a_recall_whose_deadline_passed_while_it_was_cut_is_not_sent(self, monkeypatch):
        spy = _spy(monkeypatch, mrecall.core)
        clock = itertools.count(100.0, 2.0)
        monkeypatch.setattr(mrecall, "time", types.SimpleNamespace(monotonic=lambda: next(clock)))
        kept = mrecall.keep_decision(
            "what port", self._rows(1), deadline=103.0
        )  # flake-ok: the clock is faked and steps 2.0 per read, no wait rides on it
        assert asyncio.run(kept) is None
        spy.assert_not_awaited()

    @pytest.mark.parametrize(
        "timeout_ms, deadlines, budget", [(5000, (104.6, 104.8), 4.0), (5500, (105.1, 105.4), 5.0)]
    )
    def test_recalls_that_start_moments_apart_get_one_budget_and_one_probe(
        self, monkeypatch, timeout_ms, deadlines, budget
    ):
        _lane(monkeypatch, timeout_ms=timeout_ms)
        rooms = []
        monkeypatch.setattr(
            prompt_budget, "prompt_room", lambda **kwargs: rooms.append(kwargs["max_wait_s"])
        )
        monkeypatch.setattr(mrecall, "time", types.SimpleNamespace(monotonic=lambda: 100.0))
        waits = []
        for deadline in deadlines:
            spy = _spy(monkeypatch, mrecall.core)
            kept = mrecall.keep_decision(
                "what port", self._rows(1), deadline=deadline
            )  # flake-ok: the clock is faked at 100.0, no wait rides on it
            asyncio.run(kept)
            waits.append(_sent(spy)[2]["max_wait_s"])
        assert _a_long_call_after_a_timed_out_probe(monkeypatch, *waits) is prompt_fit.SKIP
        assert waits == rooms == [budget, budget]

    def test_a_snippet_the_cut_leaves_nothing_of_is_sent_at_the_next_rung(self, room, monkeypatch):
        snippet = "x" * 64 + " the port is 8106 " * 5
        assert mrecall.cut_head(snippet, mrecall.SNIPPET_RUNGS[0]) == mrecall.MARK
        spy = _spy(monkeypatch, mrecall.core)
        rows = [{"key": "m0", "snippet": snippet}, *self._rows(1)]
        asyncio.run(mrecall.keep_decision(HUGE, rows, session_key="s"))
        state, _, kwargs = _sent(spy)
        assert kwargs["extra"]["prompt_trim"]
        first, second = (row["snippet"] for row in state["candidates"])
        assert first.startswith("x" * 64) and "port" in first
        assert len(second) <= mrecall.SNIPPET_RUNGS[0]

    def test_a_short_recall_is_untouched(self, room, monkeypatch):
        room(100000)
        spy = _spy(monkeypatch, mrecall.core)
        rows = self._rows(2)
        asyncio.run(mrecall.keep_decision("what port", rows, session_key="s"))
        state, _, kwargs = _sent(spy)
        assert state == mrecall.build_state("what port", rows)
        assert "prompt_trim" not in kwargs["extra"]


class TestMessageSteer:
    def _steer(self, monkeypatch, text, activity="", running=""):
        monkeypatch.setattr(steer, "turn_budget", lambda: 4000)
        monkeypatch.setattr(
            steer, "running_turn_excerpts", lambda rows, budget: (running, activity)
        )
        spy = AsyncMock(return_value=None)
        monkeypatch.setattr("kiro_crew.decisions.decide", spy)
        asyncio.run(steer.steer_or_queue(text, session_key="s"))
        return spy

    def test_activity_goes_first_keeping_its_newest_end(self, room, monkeypatch):
        activity = "old step " * 100 + "NEWEST"
        spy = self._steer(monkeypatch, "stop", activity=activity, running="fix the bug")
        state, questions, kwargs = _sent(spy)
        assert prompt_budget.prompt_size(state, questions) <= ROOM
        assert state["running_turn"]["message"] == "fix the bug"
        assert state["running_turn"]["activity"].endswith("NEWEST")
        assert kwargs["extra"]["turn_chars"] == len("fix the bug") + len(
            state["running_turn"]["activity"]
        )

    def test_an_activity_just_over_the_floor_is_cut_to_it_before_it_is_dropped(self):
        plan = steer._trim_plan("", "x" * 300)
        assert [chars for _, chars, _ in plan[:3]] == [300, points.MIN_MESSAGE_CHARS, 0]

    def test_a_cut_message_keeps_no_part_of_a_key(self, room, monkeypatch):
        spy = self._steer(monkeypatch, KEYS, activity=KEYS, running="fix the bug")
        state, _, kwargs = _sent(spy)
        assert kwargs["extra"]["prompt_trim"]
        assert len(state["message"]) < len(KEYS)
        assert _no_part_of_a_key(state["message"])

    def test_a_cut_activity_keeps_no_part_of_a_key(self, room, monkeypatch):
        room(600)
        spy = self._steer(monkeypatch, "stop", activity=KEYS, running="fix the bug")
        state, _, kwargs = _sent(spy)
        activity = state["running_turn"]["activity"]
        assert kwargs["extra"]["prompt_trim"]
        assert 0 < len(activity) < len(KEYS)
        assert _no_part_of_a_key(activity)

    def test_one_huge_message_with_no_running_turn_is_cut(self, room, monkeypatch):
        spy = self._steer(monkeypatch, HUGE)
        state, questions, _ = _sent(spy)
        assert "running_turn" not in state
        assert prompt_budget.prompt_size(state, questions) <= ROOM

    def test_a_short_send_is_untouched(self, room, monkeypatch):
        room(100000)
        spy = self._steer(monkeypatch, "stop", activity="ran tests", running="fix it")
        state, _, kwargs = _sent(spy)
        assert state == steer.build_state("stop", running_message="fix it", activity="ran tests")
        assert "prompt_trim" not in kwargs["extra"]


def test_a_measured_local_time_replaces_the_preset_s_declared_one(monkeypatch):
    from kiro_crew.decisions import local_models

    preset = local_models.get("strands-decider-2b")
    endpoint = local_models.endpoint_for(preset.default_port)
    cfg = types.SimpleNamespace(
        decisions=types.SimpleNamespace(
            provider=types.SimpleNamespace(
                endpoint=endpoint, model=preset.model, timeout_ms=5000
            )  # flake-ok: a config stand-in gate.capabilities reads, no wait rides on it
        )
    )
    monkeypatch.setattr(gate, "_decisions_config", lambda config: config.decisions)
    declared = gate.capabilities(cfg)
    assert declared is not None and declared.latency_ms >= round(preset.p50_secs * 1000)
    for _ in range(prompt_fit.SAMPLES_NEEDED):
        call = prompt_fit.Call(
            key=(endpoint, gate.lane_model(cfg, lane=gate.LANE_ENDPOINT)), tokens=600, alone=True
        )
        prompt_fit.note_answer(call, 8400.0)
    assert gate.capabilities(cfg).latency_ms == 8400


def test_the_questions_are_typed_choices():
    assert isinstance(sel.build_questions([{"key": "a", "description": "does a thing"}])[0], Choice)
