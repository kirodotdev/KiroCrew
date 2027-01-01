"""A local model's prompt that its measured cost says would outlast the budget is not sent."""

import asyncio

import pytest
from test_decisions_gate import consent  # noqa: F401 - fixture
from test_decisions_gate import install_impl  # noqa: F401 - fixture
from test_decisions_gate import log_home  # noqa: F401 - fixture
from test_decisions_gate import (
    POINT,
    QUESTIONS,
    _config,
    _ExplodingOracle,
    _RaisingOracle,
    _RecordingOracle,
)

from kiro_crew.decisions import gate as gate_mod
from kiro_crew.decisions import prompt_fit
from kiro_crew.decisions import provider as provider_mod
from kiro_crew.decisions.gate import decide

#: About 250 estimated tokens, over ``MIN_SAMPLE_TOKENS``, so its answer is measured.
MEASURED_STATE = "word " * 200
#: About 5,000 estimated tokens: twenty times the measured prompt.
LONG_STATE = "word " * 4000
#: Every call's measured round trip: 0.4 ms per token for the measured prompt, so
#: the long one is predicted at about 2 s against the 1 s budget.
ANSWER_MS = 100


@pytest.fixture
def local_spec(monkeypatch):
    """The endpoint lane answered by the local preset spec, as for an attested preset.

    Every round trip reads :data:`ANSWER_MS`, so no test depends on a real clock.
    """

    def _set(spec_id=provider_mod.PROVIDER_LOCAL):
        spec = provider_mod.get(spec_id)
        monkeypatch.setattr(gate_mod, "_select_spec", lambda lane, provider: spec)

    monkeypatch.setattr(
        gate_mod,
        "_elapsed_ms",
        lambda started: elapsed[0],  # flake-ok: a fake clock reading, never a real wait
    )
    _set()
    return _set


#: The round trip every call reads, in ms; a test that times out sets it to the wait.
elapsed = [ANSWER_MS]


@pytest.fixture(autouse=True)
def _answer_ms():
    elapsed[0] = ANSWER_MS
    yield
    elapsed[0] = ANSWER_MS


def _ask(state, **kwargs):
    config = _config(timeout_ms=1000)  # flake-ok: every oracle answers at once; no real wait
    return asyncio.run(decide(POINT, state, QUESTIONS, config=config, **kwargs))


def _measure(times=prompt_fit.SAMPLES_NEEDED):
    for _ in range(times):
        assert _ask(MEASURED_STATE) is not None


def _time_out_once(install, state, budget_ms=1000, **kwargs):
    """Send *state* once as a probe that waits out its whole budget."""
    elapsed[0] = budget_ms
    install(_RaisingOracle(asyncio.TimeoutError()))
    assert _ask(state, **kwargs) is None
    elapsed[0] = ANSWER_MS


def test_a_long_prompt_is_skipped_once_measured_answers_predict_it_outlasts_the_budget(
    install_impl, log_home, local_spec  # noqa: F811
):
    install_impl(_RecordingOracle())
    _measure()
    _time_out_once(install_impl, LONG_STATE)
    oracle = install_impl(_ExplodingOracle())
    assert _ask(LONG_STATE) is None
    assert oracle.entered is False
    rows = log_home()
    assert [r["error"] for r in rows][-2:] == [
        gate_mod.ERROR_TIMEOUT,
        gate_mod.ERROR_SKIPPED_PROMPT_LENGTH,
    ]
    assert rows[-1]["latency_ms"] == 0


def test_a_prompt_longer_than_any_measured_goes_out_once_as_a_probe(
    install_impl, log_home, local_spec  # noqa: F811
):
    """The answers say too long, but nothing that long was measured: it may fit."""
    oracle = install_impl(_RecordingOracle())
    _measure()
    assert _ask(LONG_STATE) is not None
    assert _ask(LONG_STATE) is not None, "the probe answered, so the old samples went"
    assert len(oracle.calls) == prompt_fit.SAMPLES_NEEDED + 2


def test_a_prompt_that_fits_is_still_sent(install_impl, log_home, local_spec):  # noqa: F811
    oracle = install_impl(_RecordingOracle())
    _measure()
    _time_out_once(install_impl, MEASURED_STATE)
    install_impl(oracle)
    assert _ask(MEASURED_STATE) is not None
    assert len(oracle.calls) == prompt_fit.SAMPLES_NEEDED + 1


def test_until_enough_answers_are_measured_a_long_prompt_goes_out(
    install_impl, log_home, local_spec  # noqa: F811
):
    oracle = install_impl(_RecordingOracle())
    _measure(prompt_fit.SAMPLES_NEEDED - 1)
    _time_out_once(install_impl, LONG_STATE)
    install_impl(oracle)
    assert _ask(LONG_STATE) is not None
    assert len(oracle.calls) == prompt_fit.SAMPLES_NEEDED


def test_a_provider_error_teaches_no_cost(install_impl, log_home, local_spec):  # noqa: F811
    install_impl(_RaisingOracle(ConnectionError()))
    for _ in range(prompt_fit.SAMPLES_NEEDED):
        assert _ask(MEASURED_STATE) is None
    _time_out_once(install_impl, LONG_STATE)
    recording = install_impl(_RecordingOracle())
    assert _ask(LONG_STATE) is not None
    assert len(recording.calls) == 1


def test_timeouts_teach_that_a_prompt_that_long_costs_the_whole_budget(
    install_impl, log_home, local_spec  # noqa: F811
):
    """So a model whose every prompt is long stops being sent them."""
    elapsed[0] = 1000
    install_impl(_RaisingOracle(asyncio.TimeoutError()))
    for _ in range(prompt_fit.SAMPLES_NEEDED):
        assert _ask(LONG_STATE) is None
    oracle = install_impl(_ExplodingOracle())
    assert _ask(LONG_STATE) is None
    assert oracle.entered is False
    errors = [r["error"] for r in log_home()]
    assert errors == [gate_mod.ERROR_TIMEOUT] * prompt_fit.SAMPLES_NEEDED + [
        gate_mod.ERROR_SKIPPED_PROMPT_LENGTH
    ]


def test_a_short_answer_teaches_no_cost(install_impl, log_home, local_spec):  # noqa: F811
    """Under ``MIN_SAMPLE_TOKENS`` the request's fixed cost would read as per-token cost."""
    oracle = install_impl(_RecordingOracle())
    for _ in range(prompt_fit.SAMPLES_NEEDED):
        assert _ask("short") is not None
    _time_out_once(install_impl, LONG_STATE)
    install_impl(oracle)
    assert _ask(LONG_STATE) is not None
    assert len(oracle.calls) == prompt_fit.SAMPLES_NEEDED + 1


def test_a_hosted_provider_is_never_skipped(install_impl, log_home, local_spec):  # noqa: F811
    """Even with a cost measured for the very endpoint and model it names."""
    install_impl(_RecordingOracle())
    _measure()
    _time_out_once(install_impl, LONG_STATE)
    local_spec(provider_mod.PROVIDER_HOSTED)
    oracle = install_impl(_RecordingOracle())
    assert _ask(LONG_STATE) is not None
    assert len(oracle.calls) == 1


def test_max_wait_narrows_the_deadline_the_prompt_is_held_against(
    install_impl, log_home, local_spec  # noqa: F811
):
    install_impl(_RecordingOracle())
    _measure()
    middling = "word " * 400
    _time_out_once(
        install_impl,
        middling,
        budget_ms=50,  # flake-ok: sets the fake elapsed time; the oracle raises at once
        max_wait_s=0.05,
    )
    oracle = install_impl(_ExplodingOracle())
    assert _ask(middling, max_wait_s=0.05) is None
    assert oracle.entered is False
    sent = install_impl(_RecordingOracle())
    assert _ask(middling) is not None, "under the full budget the same prompt fits"
    assert len(sent.calls) == 1


@pytest.fixture(autouse=True)
def clock(_floor_monkeypatch):
    now = [1000.0]
    _floor_monkeypatch.setattr(prompt_fit, "_clock", lambda: now[0])
    return now


def test_a_skipped_prompt_is_probed_again_once_nothing_that_long_was_measured_lately(
    install_impl, log_home, local_spec, clock  # noqa: F811
):
    """A cost measured on a busy machine is dropped and measured again, not kept."""
    oracle = install_impl(_RecordingOracle())
    _measure()
    _time_out_once(install_impl, LONG_STATE)
    install_impl(oracle)
    assert _ask(LONG_STATE) is None
    clock[0] += prompt_fit.PROBE_SECS / 2
    for _ in range(prompt_fit.SAMPLES_NEEDED):
        assert _ask(MEASURED_STATE) is not None, "shorter answers do not put the probe off"
    assert _ask(LONG_STATE) is None
    clock[0] += prompt_fit.PROBE_SECS / 2
    for _ in range(prompt_fit.SAMPLES_NEEDED + 1):
        assert _ask(LONG_STATE) is not None
    assert len(oracle.calls) == 2 * prompt_fit.SAMPLES_NEEDED + prompt_fit.SAMPLES_NEEDED + 1


def test_a_timeout_the_provider_raised_before_the_deadline_teaches_nothing(
    install_impl, log_home, local_spec  # noqa: F811
):
    install_impl(_RaisingOracle(asyncio.TimeoutError()))
    for _ in range(prompt_fit.SAMPLES_NEEDED):
        assert _ask(LONG_STATE) is None
    oracle = install_impl(_RecordingOracle())
    assert _ask(LONG_STATE) is not None
    assert len(oracle.calls) == 1


def test_a_timeout_under_a_fractional_budget_still_stops_the_next_prompt(
    install_impl, log_home, local_spec  # noqa: F811
):
    elapsed[0] = 235
    install_impl(_RaisingOracle(asyncio.TimeoutError()))
    for _ in range(prompt_fit.SAMPLES_NEEDED):
        assert _ask(LONG_STATE, max_wait_s=0.2345) is None
    oracle = install_impl(_ExplodingOracle())
    assert _ask(LONG_STATE, max_wait_s=0.2345) is None
    assert oracle.entered is False


class TestCost:
    KEY = ("http://127.0.0.1:8106/v1/systemone", "strands-decider-2b")

    @staticmethod
    def _answer(ms, tokens=1000, alone=True):
        prompt_fit.note_answer(prompt_fit.Call(key=TestCost.KEY, tokens=tokens, alone=alone), ms)

    def test_one_size_predicts_by_the_median_rate(self):
        for ms in (1000, 9000, 2000):
            self._answer(ms)
        assert prompt_fit._predicted_ms(self.KEY, 1000) == 2000

    def test_a_fixed_cost_is_fitted_apart_over_a_spread_of_sizes(self):
        """On a CPU where a fixed cost dominates short prompts (3.25 s at 256 tokens,
        5.42 s at 1,024), the rate of a short one alone would predict 13 s at 1,024.
        The 2,048-token point is extrapolated on their line."""
        for tokens, ms in ((256, 3252), (1024, 5424), (2048, 8320)):
            self._answer(ms, tokens=tokens)
        assert prompt_fit._predicted_ms(self.KEY, 1024) == pytest.approx(5424, rel=0.05)

    def test_time_per_token_growing_with_length_predicts_by_the_median_rate(self):
        for tokens, ms in ((300, 2900), (890, 9600), (1620, 19900)):
            self._answer(ms, tokens=tokens)
        assert prompt_fit._predicted_ms(self.KEY, 1000) == pytest.approx(1000 * 9600 / 890)

    def test_one_outlying_answer_moves_nothing(self):
        for ms in (1000, 1000, 1000, 1000, 50000):
            self._answer(ms)
        assert prompt_fit._predicted_ms(self.KEY, 1000) == 1000

    @staticmethod
    def _timeout(tokens, budget_secs=1.0):
        call = prompt_fit.Call(key=TestCost.KEY, tokens=tokens, alone=True)
        prompt_fit.note_timeout(call, budget_secs, budget_secs * 1000.0)

    def test_timeouts_stop_prompts_at_least_as_long_under_a_budget_no_longer(self):
        for _ in range(prompt_fit.SAMPLES_NEEDED):
            self._timeout(1000)
        assert prompt_fit._too_long(self.KEY, 1000, 1000.0) is True
        assert prompt_fit._too_long(self.KEY, 999, 1000.0) is False
        assert prompt_fit._too_long(self.KEY, 1000, 2000.0) is False

    def test_a_timeout_leaves_the_answers_fit_alone(self):
        """A timeout is only a floor: as a sample it would pull a fitted rate down."""
        for _ in range(prompt_fit.SAMPLES_NEEDED):
            self._answer(10000)
        for _ in range(prompt_fit.SAMPLES_KEPT):
            self._timeout(5000)
        assert prompt_fit._predicted_ms(self.KEY, 1000) == 10000

    def test_one_outlying_answer_over_a_spread_of_sizes_moves_the_fit_little(self):
        for tokens in (300, 600, 900, 1200, 1500):
            self._answer(1000 + 2 * tokens, tokens=tokens)
        self._answer(60000, tokens=600)
        assert prompt_fit._predicted_ms(self.KEY, 1000) == pytest.approx(3000, rel=0.1)

    def test_calls_to_two_models_on_one_server_queue_behind_each_other(self):
        spec = provider_mod.get(provider_mod.PROVIDER_LOCAL)
        provider = _config().decisions.provider
        first = prompt_fit.begin(spec, provider, "a", lambda: "x", 1.0)
        second = prompt_fit.begin(spec, provider, "b", lambda: "x", 1.0)
        assert (first.alone, second.alone) == (True, False)
        prompt_fit.finish(first)
        prompt_fit.finish(second)

    def test_an_answered_probe_keeps_a_timeout_under_a_shorter_budget_than_it_took(self):
        for _ in range(prompt_fit.SAMPLES_NEEDED):
            self._timeout(1000)  # the default 1 s budget
        probe = prompt_fit.Call(key=self.KEY, tokens=2000, alone=True, probe=True)
        prompt_fit.note_answer(probe, 9000)
        assert prompt_fit._too_long(self.KEY, 1000, 1000.0) is True
        prompt_fit.note_answer(probe, 500)
        assert prompt_fit._too_long(self.KEY, 1000, 1000.0) is False

    def test_a_short_answered_probe_still_drops_the_timeouts_it_disproves(self):
        short = prompt_fit.MIN_SAMPLE_TOKENS - 50
        for _ in range(prompt_fit.SAMPLES_NEEDED):
            self._timeout(short)
        assert prompt_fit._too_long(self.KEY, short, 1000.0) is True
        probe = prompt_fit.Call(key=self.KEY, tokens=short, alone=True, probe=True)
        prompt_fit.note_answer(probe, 500)
        assert prompt_fit._too_long(self.KEY, short, 1000.0) is False
        assert self.KEY not in prompt_fit._samples, "too short to sample"

    def test_one_probe_at_a_time_per_model(self):
        spec = provider_mod.get(provider_mod.PROVIDER_LOCAL)
        provider = _config().decisions.provider
        key = (provider.endpoint, "m")
        for _ in range(prompt_fit.SAMPLES_NEEDED):
            prompt_fit.note_answer(prompt_fit.Call(key=key, tokens=250, alone=True), 1000)
        first = prompt_fit.begin(spec, provider, "m", lambda: "word " * 4000, 1.0)
        assert first.probe is True
        assert prompt_fit.begin(spec, provider, "m", lambda: "word " * 4000, 1.0) is prompt_fit.SKIP
        prompt_fit.finish(first)
        assert prompt_fit.begin(spec, provider, "m", lambda: "word " * 4000, 1.0).probe is True

    def test_a_call_that_queued_behind_another_teaches_no_cost(self):
        for _ in range(prompt_fit.SAMPLES_NEEDED):
            self._answer(9000, alone=False)
        assert prompt_fit._predicted_ms(self.KEY, 1000) is None

    def test_a_call_started_while_another_is_in_flight_is_not_alone(self):
        spec = provider_mod.get(provider_mod.PROVIDER_LOCAL)
        provider = _config().decisions.provider
        first = prompt_fit.begin(spec, provider, "m", lambda: "x", 1.0)
        second = prompt_fit.begin(spec, provider, "m", lambda: "x", 1.0)
        assert (first.alone, second.alone) == (True, False)
        prompt_fit.finish(first)
        prompt_fit.finish(second)
        assert prompt_fit.begin(spec, provider, "m", lambda: "x", 1.0).alone is True

    def test_a_render_that_raises_sends_the_call_unmeasured(self):
        def _boom():
            raise ValueError("unrenderable")

        spec = provider_mod.get(provider_mod.PROVIDER_LOCAL)
        assert prompt_fit.begin(spec, _config().decisions.provider, "m", _boom, 1.0) is None

    def test_an_endpoint_spelled_with_spaces_keeps_the_same_history(self):
        spec = provider_mod.get(provider_mod.PROVIDER_LOCAL)
        provider = _config().decisions.provider
        key = (provider.endpoint, "m")
        for _ in range(prompt_fit.SAMPLES_NEEDED):
            prompt_fit.note_answer(prompt_fit.Call(key=key, tokens=250, alone=True), 100)
        spaced = type("P", (), {"endpoint": f"  {provider.endpoint}\n"})()
        assert prompt_fit.typical_ms(spec, spaced, "m") == 100
        assert prompt_fit.token_room(spec, spaced, "m", 1.0) is not None
        first = prompt_fit.begin(spec, provider, "m", lambda: "x", 1.0)
        second = prompt_fit.begin(spec, spaced, "m", lambda: "x", 1.0)
        assert (first.alone, second.alone) == (True, False)
        prompt_fit.finish(first)
        prompt_fit.finish(second)

    def test_only_the_models_written_last_keep_their_history(self):
        keys = [(f"http://127.0.0.1:{8100 + i}/v1", "m") for i in range(prompt_fit.MODELS_KEPT + 2)]
        for key in keys:
            prompt_fit.note_answer(prompt_fit.Call(key=key, tokens=250, alone=True), 100)
            prompt_fit.note_timeout(prompt_fit.Call(key=key, tokens=250, alone=True), 1.0, 1000.0)
        kept = keys[-prompt_fit.MODELS_KEPT :]
        assert list(prompt_fit._samples) == kept
        assert list(prompt_fit._timeouts) == kept
        prompt_fit.note_answer(prompt_fit.Call(key=kept[0], tokens=250, alone=True), 100)
        assert list(prompt_fit._samples) == [*kept[1:], kept[0]]
        assert len(prompt_fit._samples[kept[0]]) == 2

    def test_non_ascii_counts_one_token_a_character(self):
        assert prompt_fit.prompt_tokens("abcd" * 10) == 10
        assert prompt_fit.prompt_tokens("字" * 10) == 10
