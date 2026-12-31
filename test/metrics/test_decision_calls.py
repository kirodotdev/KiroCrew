"""``kirocrew.decisions.calls``, ``.latency`` and ``.burst``.

Two layers. The helpers in ``metrics/decision_calls.py`` are driven directly to
pin the closed attribute sets and the burst windows; then the REAL
``gate.decide`` is driven with an in-process provider double, so the claim "one
count per row the gate writes" is checked against the gate rather than restated.
No network, no real recorder: ``get_recorder`` is patched to a capturing double,
and the decision log writes under ``tmp_path``.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_crew.config.sections import (
    DECISION_PROVIDER_ENDPOINT_DEFAULT,
    DecisionProviderConfig,
    DecisionsConfig,
)
from kiro_crew.decisions import gate as gate_mod
from kiro_crew.decisions import log as log_mod
from kiro_crew.decisions import provider as provider_mod
from kiro_crew.decisions.types import Answer, Choice
from kiro_crew.metrics import decision_calls as dc

POINT = "skills.select"
QUESTIONS = [Choice(id="verdict", prompt="Which skill?", options=["NONE", "DUP"])]


class _CapturingRecorder:
    def __init__(self) -> None:
        self.counters: list[dict] = []
        self.hist: list[dict] = []

    def counter(self, name, value=1, *, unit="1", attrs=None, **kwargs) -> None:
        self.counters.append({"name": name, "value": value, "attrs": dict(attrs or {})})

    def histogram(self, name, value, *, unit="ms", attrs=None, **kwargs) -> None:
        self.hist.append({"name": name, "value": value, "unit": unit, "attrs": dict(attrs or {})})

    def named(self, name: str) -> list[dict]:
        return [c for c in self.counters + self.hist if c["name"] == name]


@pytest.fixture(autouse=True)
def clean_burst_windows():
    dc.reset_burst_windows()
    yield
    dc.reset_burst_windows()


@pytest.fixture
def rec():
    r = _CapturingRecorder()
    with patch("kiro_crew.metrics.decision_calls._ready_recorder", return_value=r):
        yield r


class TestClosedAttributes:
    @pytest.mark.parametrize(
        ("error", "outcome"),
        [
            (None, "ok"),
            (gate_mod.ERROR_TIMEOUT, "timeout"),
            (gate_mod.ERROR_PROVIDER, "provider"),
            ("provider:busy", "provider"),
            ("provider:unreachable", "provider"),
            (gate_mod.ERROR_INVALID_RESULT, "invalid"),
            (gate_mod.ERROR_REFUSED_PREFIX + "cooldown", "refused"),
            (gate_mod.ERROR_REFUSED_PREFIX + "unspecified", "refused"),
            ("some-new-category", "other"),
            (42, "other"),
        ],
    )
    def test_outcome_folds_the_row_error(self, error, outcome):
        assert dc.outcome_for_error(error) == outcome

    @pytest.mark.parametrize("error", sorted(gate_mod.SCRUB_ERRORS))
    def test_every_scrub_category_is_scrubbed(self, error):
        assert dc.outcome_for_error(error) == "scrubbed"

    def test_lane_is_labelled_by_role(self):
        assert dc.lane_label(gate_mod.LANE_ENDPOINT) == "endpoint"
        assert dc.lane_label(gate_mod.LANE_LLM) == "llm"
        assert dc.lane_label("bogus") == "other"
        assert dc.lane_label(None) == "other"

    def test_every_registered_provider_has_a_closed_kind(self):
        for spec in provider_mod.providers():
            assert dc.provider_kind_for(spec) == spec.kind
            assert spec.kind in dc.PROVIDER_KINDS

    def test_an_edition_entry_is_counted_apart_from_hosted(self):
        entry = SimpleNamespace(id="vendor-model", provider=lambda cfg, model: None)
        spec = provider_mod.entry_spec(entry)
        assert spec.kind == provider_mod.KIND_HOSTED
        assert dc.provider_kind_for(spec) == "edition"

    def test_an_unreadable_spec_is_other(self):
        assert dc.provider_kind_for(object()) == "other"
        assert dc.provider_kind_for(SimpleNamespace(id="x", kind="made-up")) == "other"


class TestRecordDecisionCall:
    def test_an_answered_call_counts_and_times(self, rec):
        dc.record_decision_call(
            POINT, lane=gate_mod.LANE_ENDPOINT, provider_kind="hosted", error=None, latency_ms=120
        )
        (call,) = rec.named(dc.DECISION_CALLS_METRIC)
        assert call["attrs"] == {
            "point": POINT,
            "lane": "endpoint",
            "provider_kind": "hosted",
            "outcome": "ok",
        }
        (sample,) = rec.named(dc.DECISION_LATENCY_METRIC)
        assert sample["value"] == 120
        assert sample["unit"] == "ms"
        assert sample["attrs"] == {"point": POINT, "provider_kind": "hosted"}

    def test_a_failed_call_counts_but_is_not_timed(self, rec):
        dc.record_decision_call(
            POINT,
            lane=gate_mod.LANE_ENDPOINT,
            provider_kind="hosted",
            error=gate_mod.ERROR_TIMEOUT,
            latency_ms=1000,
        )
        (call,) = rec.named(dc.DECISION_CALLS_METRIC)
        assert call["attrs"]["outcome"] == "timeout"
        assert rec.named(dc.DECISION_LATENCY_METRIC) == []

    def test_a_zero_span_is_not_a_sample(self, rec):
        dc.record_decision_call(
            POINT, lane=gate_mod.LANE_ENDPOINT, provider_kind="local", error=None, latency_ms=0
        )
        assert len(rec.named(dc.DECISION_CALLS_METRIC)) == 1
        assert rec.named(dc.DECISION_LATENCY_METRIC) == []

    def test_open_values_fold_to_other(self, rec):
        dc.record_decision_call(
            "not.a.point",
            lane="weird-lane",
            provider_kind="https://example.invalid/model",
            error=None,
            latency_ms=5,
        )
        (call,) = rec.named(dc.DECISION_CALLS_METRIC)
        assert call["attrs"] == {
            "point": "other",
            "lane": "other",
            "provider_kind": "other",
            "outcome": "ok",
        }
        (sample,) = rec.named(dc.DECISION_LATENCY_METRIC)
        assert sample["attrs"] == {"point": "other", "provider_kind": "other"}

    @pytest.mark.parametrize("retired", ["tool.risk", "voice.addressed"])
    def test_a_retired_point_folds_to_other(self, rec, retired):
        """The manifest lists it as a deprecated value, and no point emits it."""
        dc.record_decision_call(
            retired,
            lane=gate_mod.LANE_ENDPOINT,
            provider_kind="hosted",
            error=None,
            latency_ms=5,
        )
        (call,) = rec.named(dc.DECISION_CALLS_METRIC)
        assert call["attrs"]["point"] == "other"

    def test_a_failing_recorder_never_raises(self):
        class _Boom:
            def counter(self, *a, **k):
                raise RuntimeError("recorder down")

        with patch("kiro_crew.metrics.decision_calls._ready_recorder", return_value=_Boom()):
            dc.record_decision_call(
                POINT, lane=gate_mod.LANE_ENDPOINT, provider_kind="hosted", error=None, latency_ms=1
            )
            dc.note_decision_started("hosted", now=0.0)


class TestBurstWindows:
    def _burst(self, rec) -> list[tuple[str, str]]:
        return [
            (c["attrs"]["provider_kind"], c["attrs"]["at_least"])
            for c in rec.named(dc.DECISION_BURST_METRIC)
        ]

    def test_each_threshold_is_counted_once_per_window(self, rec):
        for _ in range(12):
            dc.note_decision_started("hosted", now=100.25)
        assert self._burst(rec) == [
            ("hosted", "ge_1"),
            ("hosted", "ge_2"),
            ("hosted", "ge_5"),
            ("hosted", "ge_10"),
        ]

    def test_a_new_second_starts_a_new_window(self, rec):
        dc.note_decision_started("hosted", now=100.9)
        dc.note_decision_started("hosted", now=100.95)
        dc.note_decision_started("hosted", now=101.0)
        assert self._burst(rec) == [("hosted", "ge_1"), ("hosted", "ge_2"), ("hosted", "ge_1")]

    def test_provider_kinds_have_their_own_windows(self, rec):
        dc.note_decision_started("hosted", now=5.0)
        dc.note_decision_started("session_llm", now=5.1)
        dc.note_decision_started("hosted", now=5.2)
        assert self._burst(rec) == [
            ("hosted", "ge_1"),
            ("session_llm", "ge_1"),
            ("hosted", "ge_2"),
        ]

    def test_an_unknown_kind_shares_the_other_window(self, rec):
        dc.note_decision_started("made-up-a", now=7.0)
        dc.note_decision_started("made-up-b", now=7.0)
        assert self._burst(rec) == [("other", "ge_1"), ("other", "ge_2")]

    def test_a_rebuild_placeholder_keeps_the_window(self, monkeypatch):
        import kiro_crew.metrics.provider as metrics_provider

        class _Placeholder(_CapturingRecorder):
            enabled = False

        live = _CapturingRecorder()
        monkeypatch.setattr(metrics_provider, "_built_consent", None)
        with patch("kiro_crew.metrics.decision_calls._ready_recorder", return_value=live):
            dc.note_decision_started("hosted", now=80.1)
        with patch("kiro_crew.metrics.decision_calls._ready_recorder", return_value=_Placeholder()):
            dc.note_decision_started("hosted", now=80.2)
        with patch("kiro_crew.metrics.decision_calls._ready_recorder", return_value=live):
            dc.note_decision_started("hosted", now=80.3)
        assert self._burst(live) == [("hosted", "ge_1"), ("hosted", "ge_2")]

    def test_calls_while_telemetry_is_off_do_not_count_after_it_turns_on(self, monkeypatch):
        import kiro_crew.metrics.provider as metrics_provider

        class _Disabled(_CapturingRecorder):
            enabled = False

        monkeypatch.setattr(metrics_provider, "_built_consent", False)
        off = _Disabled()
        with patch("kiro_crew.metrics.decision_calls._ready_recorder", return_value=off):
            dc.note_decision_started("hosted", now=50.1)
        assert off.named(dc.DECISION_BURST_METRIC) == []
        on = _CapturingRecorder()
        with patch("kiro_crew.metrics.decision_calls._ready_recorder", return_value=on):
            dc.note_decision_started("hosted", now=50.2)
        assert self._burst(on) == [("hosted", "ge_1")]

    def test_a_rebuild_that_keeps_recording_on_keeps_the_window(self):
        first, second = _CapturingRecorder(), _CapturingRecorder()
        with patch("kiro_crew.metrics.decision_calls._ready_recorder", return_value=first):
            dc.note_decision_started("hosted", now=60.1)
        with patch("kiro_crew.metrics.decision_calls._ready_recorder", return_value=second):
            dc.note_decision_started("hosted", now=60.2)
        assert self._burst(first) == [("hosted", "ge_1")]
        assert self._burst(second) == [("hosted", "ge_2")]

    def test_no_recorder_built_yet_means_no_point_and_no_build(self, monkeypatch):
        import kiro_crew.metrics.provider as metrics_provider

        monkeypatch.setattr(metrics_provider, "_initialized", False)
        monkeypatch.setattr(metrics_provider, "_ever_built", False)
        monkeypatch.setattr(
            metrics_provider,
            "get_recorder",
            lambda: pytest.fail("a decision hook built or waited for the recorder"),
        )
        assert dc._ready_recorder() is None
        dc.note_decision_started("hosted", now=1.0)
        dc.record_decision_call(
            POINT, lane=gate_mod.LANE_ENDPOINT, provider_kind="hosted", error=None, latency_ms=5
        )

    def test_a_rebuild_gap_keeps_the_window(self):
        live = _CapturingRecorder()
        with patch("kiro_crew.metrics.decision_calls._ready_recorder", return_value=live):
            dc.note_decision_started("hosted", now=70.1)
        with patch("kiro_crew.metrics.decision_calls._ready_recorder", return_value=None):
            dc.note_decision_started("hosted", now=70.2)
        with patch("kiro_crew.metrics.decision_calls._ready_recorder", return_value=live):
            dc.note_decision_started("hosted", now=70.3)
        assert self._burst(live) == [("hosted", "ge_1"), ("hosted", "ge_2")]

    def test_a_detached_recorder_is_requested_again(self, monkeypatch):
        import kiro_crew.metrics.provider as metrics_provider

        placeholder = _CapturingRecorder()
        monkeypatch.setattr(metrics_provider, "_initialized", False)
        monkeypatch.setattr(metrics_provider, "_ever_built", True)
        monkeypatch.setattr(metrics_provider, "get_recorder", lambda: placeholder)
        assert dc._ready_recorder() is placeholder

    def test_a_built_recorder_is_read_through_get_recorder(self, monkeypatch):
        import kiro_crew.metrics.provider as metrics_provider

        live = _CapturingRecorder()
        monkeypatch.setattr(metrics_provider, "_initialized", True)
        monkeypatch.setattr(metrics_provider, "get_recorder", lambda: live)
        assert dc._ready_recorder() is live

    def test_the_labels_are_the_thresholds(self):
        assert dc.BURST_LABELS == tuple(f"ge_{n}" for n in dc.BURST_THRESHOLDS)


# The real gate.


def _config(*, timeout_ms: int = 1000):
    provider = DecisionProviderConfig(timeout_ms=timeout_ms)
    return SimpleNamespace(decisions=DecisionsConfig(bucket=100, provider=provider))


@pytest.fixture
def consented(tmp_path, monkeypatch):
    """A real consented keystone and a decision log, both under *tmp_path*."""
    path = tmp_path / "decisions_consent.json"
    path.write_text(
        json.dumps({"enabled": True, "endpoint": DECISION_PROVIDER_ENDPOINT_DEFAULT}),
        encoding="utf-8",
    )
    monkeypatch.setattr("kiro_crew.config.loader.decisions_consent_path", lambda: path)
    monkeypatch.setattr(log_mod, "log_dir", lambda: tmp_path / "decisions")


@pytest.fixture
def install_oracle(monkeypatch):
    import kiro_crew.decisions.impl_systemone as impl_mod

    def _install(oracle):
        monkeypatch.setattr(impl_mod, "SystemOneProvider", lambda provider: oracle)
        return oracle

    return _install


class _Answering:
    async def ask(self, state, questions):
        return {q.id: Answer(id=q.id, value="DUP", p=0.9) for q in questions}


class _Raising:
    async def ask(self, state, questions):
        raise ConnectionError("down")


class _TimesOut:
    async def ask(self, state, questions):
        raise asyncio.TimeoutError


class TestTheGateCountsWhatItLogs:
    def _calls(self, rec) -> list[dict]:
        return [c["attrs"] for c in rec.named(dc.DECISION_CALLS_METRIC)]

    def test_an_answered_decision(self, rec, consented, install_oracle):
        install_oracle(_Answering())
        assert asyncio.run(gate_mod.decide(POINT, "state", QUESTIONS, config=_config())) is not None
        assert self._calls(rec) == [
            {"point": POINT, "lane": "endpoint", "provider_kind": "hosted", "outcome": "ok"}
        ]
        assert [c["attrs"]["at_least"] for c in rec.named(dc.DECISION_BURST_METRIC)] == ["ge_1"]

    def test_a_provider_error(self, rec, consented, install_oracle):
        install_oracle(_Raising())
        assert asyncio.run(gate_mod.decide(POINT, "state", QUESTIONS, config=_config())) is None
        assert [c["outcome"] for c in self._calls(rec)] == ["provider"]
        assert rec.named(dc.DECISION_LATENCY_METRIC) == []
        assert [c["attrs"]["at_least"] for c in rec.named(dc.DECISION_BURST_METRIC)] == ["ge_1"]

    def test_the_latency_sample_is_the_answering_attempt_only(self, rec, consented, install_oracle):
        # A fake clock bound to the gate only: the provider double advances it by
        # exactly 250 ms while it "answers", so the sample has a known value.
        clock = [1000.0]
        fake_time = SimpleNamespace(monotonic=lambda: clock[0])

        class _TakesAQuarterSecond:
            async def ask(self, state, questions):
                clock[0] += 0.25
                return {q.id: Answer(id=q.id, value="DUP", p=0.9) for q in questions}

        install_oracle(_TakesAQuarterSecond())
        with patch.object(gate_mod, "time", fake_time):
            assert (
                asyncio.run(gate_mod.decide(POINT, "state", QUESTIONS, config=_config()))
                is not None
            )
        assert [s["value"] for s in rec.named(dc.DECISION_LATENCY_METRIC)] == [250]

    def test_a_provider_that_fails_to_build_starts_no_attempt(self, rec, consented, monkeypatch):
        import kiro_crew.decisions.impl_systemone as impl_mod

        def _boom(provider):
            raise RuntimeError("cannot build")

        monkeypatch.setattr(impl_mod, "SystemOneProvider", _boom)
        assert asyncio.run(gate_mod.decide(POINT, "state", QUESTIONS, config=_config())) is None
        assert [c["outcome"] for c in self._calls(rec)] == ["provider"]
        assert rec.named(dc.DECISION_BURST_METRIC) == []

    def test_an_attempt_is_counted_before_the_answer_arrives(self, rec, consented, install_oracle):
        seen: list[list] = []

        class _Watching:
            async def ask(self, state, questions):
                seen.append(list(rec.named(dc.DECISION_BURST_METRIC)))
                return {q.id: Answer(id=q.id, value="DUP", p=0.9) for q in questions}

        install_oracle(_Watching())
        assert asyncio.run(gate_mod.decide(POINT, "state", QUESTIONS, config=_config())) is not None
        assert len(seen) == 1 and [c["attrs"]["at_least"] for c in seen[0]] == ["ge_1"]

    def test_a_timeout(self, rec, consented, install_oracle):
        # The deadline is reached deterministically: the provider raises the
        # TimeoutError ``wait_for`` would raise, so no short real wait is needed.
        install_oracle(_TimesOut())
        result = asyncio.run(gate_mod.decide(POINT, "state", QUESTIONS, config=_config()))
        assert result is None
        assert [c["outcome"] for c in self._calls(rec)] == ["timeout"]
        assert [c["attrs"]["at_least"] for c in rec.named(dc.DECISION_BURST_METRIC)] == ["ge_1"]

    def test_a_scrub_refusal_counts_but_starts_no_provider_call(
        self, rec, consented, install_oracle
    ):
        install_oracle(_Raising())
        state = "vendor key sk-" + "a" * 32
        assert asyncio.run(gate_mod.decide(POINT, state, QUESTIONS, config=_config())) is None
        assert [c["outcome"] for c in self._calls(rec)] == ["scrubbed"]
        assert rec.named(dc.DECISION_BURST_METRIC) == []

    def test_a_refusal_that_writes_no_row_counts_nothing(self, rec, consented, install_oracle):
        install_oracle(_Answering())
        assert asyncio.run(gate_mod.decide("not.a.point", "s", QUESTIONS, config=_config())) is None
        assert rec.counters == []

    def test_a_broken_metrics_layer_does_not_change_the_answer(
        self, consented, install_oracle, monkeypatch
    ):
        install_oracle(_Answering())

        def _boom(*a, **k):
            raise RuntimeError("metrics down")

        monkeypatch.setattr(dc, "record_decision_call", _boom)
        monkeypatch.setattr(dc, "note_decision_started", _boom)
        monkeypatch.setattr(dc, "provider_kind_for", _boom)
        answers = asyncio.run(gate_mod.decide(POINT, "state", QUESTIONS, config=_config()))
        assert answers is not None and answers["verdict"].value == "DUP"
