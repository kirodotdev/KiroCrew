from __future__ import annotations

import json
import math

import pytest

from kiro_crew.decisions import calibration
from kiro_crew.decisions import log as log_mod
from kiro_crew.decisions.calibration import Sample
from kiro_crew.decisions.points import model_route
from kiro_crew.decisions.types import Answer


@pytest.fixture
def home(tmp_path, monkeypatch):
    directory = tmp_path / "decisions"
    monkeypatch.setattr(log_mod, "log_dir", lambda: directory)
    monkeypatch.setattr(calibration, "peek_data_home", lambda: tmp_path)
    return directory


def _decision(
    turn_id,
    vector,
    chosen,
    *,
    point="model.route",
    error=None,
    answers=None,
    model=None,
    provider_model=None,
):
    options = [f"o{index}" for index in range(len(vector))]
    answer = Answer("q", options[chosen], vector[chosen], None, probabilities=tuple(vector))
    extra = {"turn_id": turn_id}
    if model is not None:
        extra["model"] = model
    if provider_model is not None:
        extra["provider_model"] = provider_model
    return log_mod.build_row(
        point=point,
        session_key="s",
        latency_ms=10,
        answers={"q": answer} if answers is None else answers,
        error=error,
        extra=extra,
    )


def _verdict(turn_id, verdict, side="jev"):
    return log_mod.build_feedback_row(turn_id=turn_id, verdict=verdict, side=side)


def _round_trip(rows):
    return [json.loads(json.dumps(row)) for row in rows]


def _samples(vector, chosen, correct, wrong, point="model.route"):
    out = [Sample(point, tuple(vector), chosen, True) for _ in range(correct)]
    out += [Sample(point, tuple(vector), chosen, False) for _ in range(wrong)]
    return out


class TestJoin:
    def test_a_jev_verdict_labels_the_decision_with_its_turn_id(self):
        rows = _round_trip(
            [_decision("t1", [0.2, 0.7, 0.1], 1), _verdict("t1", "right"), _verdict("t2", "wrong")]
        )
        assert calibration.samples_from_rows(rows) == [
            Sample("model.route", (0.2, 0.7, 0.1), 1, True)
        ]

    def test_the_latest_verdict_wins_and_a_retraction_drops_the_label(self):
        rows = _round_trip(
            [
                _decision("t1", [0.6, 0.4], 0),
                _decision("t2", [0.6, 0.4], 0),
                _verdict("t1", "right"),
                _verdict("t1", "wrong"),
                _verdict("t2", "right"),
                _verdict("t2", None),
            ]
        )
        assert calibration.samples_from_rows(rows) == [Sample("model.route", (0.6, 0.4), 0, False)]

    def test_an_unknown_verdict_leaves_the_earlier_label_in_place(self):
        unknown = dict(_verdict("t1", "right"), verdict="typo")
        missing = {key: value for key, value in unknown.items() if key != "verdict"}
        rows = _round_trip(
            [_decision("t1", [0.6, 0.4], 0), _verdict("t1", "right"), unknown, missing]
        )
        assert calibration.samples_from_rows(rows) == [Sample("model.route", (0.6, 0.4), 0, True)]

    def test_a_baseline_verdict_is_not_a_label_for_the_model(self):
        rows = _round_trip([_decision("t1", [0.6, 0.4], 0), _verdict("t1", "wrong", "baseline")])
        assert calibration.samples_from_rows(rows) == []

    def test_a_verdict_on_an_escalated_tier_is_not_a_label_for_the_raw_answer(self):
        def outcome(turn_id, tier, answered):
            routed = {"turn_id": turn_id, "tier": tier, "p": 0.7}
            if tier != answered:
                routed["escalated_from"] = answered
            return log_mod.build_row(
                point="model.route",
                session_key="s",
                latency_ms=10,
                extra=model_route.build_outcome(routed),
            )

        rows = _round_trip(
            [
                _decision("raised", [0.7, 0.2, 0.1], 0),
                _verdict("raised", "right"),
                outcome("raised", "medium", "simple"),
                _decision("kept", [0.6, 0.3, 0.1], 0),
                outcome("kept", "simple", "simple"),
                _verdict("kept", "right"),
            ]
        )
        assert calibration.samples_from_rows(rows) == [
            Sample("model.route", (0.6, 0.3, 0.1), 0, True)
        ]

    def test_rows_without_a_usable_single_distribution_are_skipped(self):
        two = {
            "a": Answer("a", "x", 0.6, None, probabilities=(0.6, 0.4)),
            "b": Answer("b", "x", 0.6, None, probabilities=(0.6, 0.4)),
        }
        rows = _round_trip(
            [
                _decision("multi", [0.6, 0.4], 0, answers=two),
                _decision("failed", [0.6, 0.4], 0, error="timeout"),
                _decision("bare", [0.6, 0.4], 0, answers={"q": Answer("q", "x", 0.6)}),
                _decision("single", [1.0], 0),
            ]
        )
        strip = ("compaction.keep", "memory.recall", "nudge.wake")
        rows += _round_trip([_decision(point, [0.6, 0.4], 0, point=point) for point in strip])
        rows += _round_trip(
            [_verdict(t, "right") for t in ("multi", "failed", "bare", "single", *strip)]
        )
        assert calibration.samples_from_rows(rows) == []

    def test_a_p_too_large_for_a_float_skips_the_row(self):
        rows = _round_trip([_decision("t1", [0.6, 0.4], 0), _verdict("t1", "right")])
        rows[0]["answers"]["q"]["p"] = 10**400
        assert calibration.samples_from_rows(rows) == []

    def test_a_p_matching_no_entry_of_the_vector_skips_the_row(self):
        rows = _round_trip([_decision("t1", [0.6, 0.4], 0), _verdict("t1", "right")])
        rows[0]["answers"]["q"]["p"] = 0.5
        assert calibration.samples_from_rows(rows) == []


class TestReadRows:
    def test_day_files_are_read_in_order_and_strangers_and_bad_lines_skipped(self, home):
        assert log_mod.append(_decision("t1", [0.6, 0.4], 0))
        assert log_mod.append(_verdict("t1", "right"))
        today = log_mod.log_path()
        earlier = today.with_name("decisions-20000101.jsonl")
        earlier.write_text(json.dumps(_verdict("t1", "wrong")) + "\n")
        with open(today, "a", encoding="utf-8") as handle:
            handle.write("not json\n[1, 2]\n")
        (home / "notes.jsonl").write_text(json.dumps(_verdict("t1", "wrong")) + "\n")
        rows = list(calibration.read_rows())
        assert [row.get("kind") for row in rows] == ["feedback", None, "feedback"]
        assert calibration.samples_from_rows(rows) == [Sample("model.route", (0.6, 0.4), 0, True)]

    def test_a_row_holding_a_unicode_line_separator_is_read_whole(self, home):
        assert log_mod.append(_decision("t1", [0.6, 0.4], 0, model="lane\u2028b"))
        assert log_mod.append(_verdict("t1", "right"))
        rows = list(calibration.read_rows())
        assert calibration.samples_from_rows(rows) == [
            Sample("model.route", (0.6, 0.4), 0, True, "lane\u2028b")
        ]

    def test_a_missing_directory_yields_nothing(self, home):
        assert list(calibration.read_rows()) == []

    def test_the_default_directory_is_read_without_creating_the_data_home(
        self, tmp_path, monkeypatch
    ):
        fresh = tmp_path / "fresh-home"
        monkeypatch.setenv("KIROCREW_HOME", str(fresh))
        assert calibration.peek_data_home() == fresh.resolve()
        assert list(calibration.read_rows()) == []
        assert not fresh.exists()


class TestFit:
    def test_temperature_one_renormalizes_to_the_raw_probability(self):
        sample = Sample("p", (0.2, 0.7, 0.1), 1, True)
        assert calibration.scaled_probability(sample, 1.0) == pytest.approx(0.7)

    def test_a_rounded_zero_is_read_as_the_floor(self):
        samples = _samples([0.0, 1.0], 1, 30, 10) + _samples([0.0, 0.5, 0.5], 1, 5, 5)
        assert 0.0 < calibration.scaled_probability(samples[0], 2.0) < 1.0
        assert math.isfinite(calibration.negative_log_likelihood(samples, 1.0))
        low, high = calibration.TEMPERATURE_RANGE
        assert low <= calibration.fit_temperature(samples) <= high

    def test_an_overconfident_model_gets_a_temperature_above_one(self):
        samples = _samples([0.9, 0.1], 0, correct=60, wrong=40)
        temperature = calibration.fit_temperature(samples)
        assert temperature > 1.0
        assert calibration.scaled_probability(samples[0], temperature) == pytest.approx(
            0.6, abs=0.01
        )

    def test_an_underconfident_model_gets_a_temperature_below_one(self):
        samples = _samples([0.6, 0.4], 0, correct=95, wrong=5)
        temperature = calibration.fit_temperature(samples)
        assert temperature < 1.0
        assert calibration.scaled_probability(samples[0], temperature) == pytest.approx(
            0.95, abs=0.01
        )

    def test_a_confident_miss_costs_more_as_the_temperature_falls(self):
        samples = _samples([0.6, 0.4], 0, 49, 0) + _samples([0.99, 0.01], 0, 0, 1)
        low = calibration.TEMPERATURE_RANGE[0]
        assert calibration.negative_log_likelihood(samples, low) == pytest.approx(1.838, abs=1e-3)
        assert calibration.negative_log_likelihood(samples, 0.3) == pytest.approx(0.532, abs=1e-3)
        assert calibration.fit_temperature(samples) == pytest.approx(0.34, abs=0.01)

    def test_reliability_bins_and_ece(self):
        samples = _samples([0.9, 0.1], 0, 6, 4) + _samples([0.6, 0.4], 0, 9, 1)
        bins, ece = calibration.reliability(samples)
        assert [(b["from"], b["samples"], b["accuracy"]) for b in bins] == [
            (0.5, 10, 0.9),
            (0.9, 10, 0.6),
        ]
        assert ece == pytest.approx(0.5 * 0.3 + 0.5 * 0.3)

    def test_threshold_is_the_lowest_cut_meeting_the_target_with_support(self):
        samples = (
            _samples([0.95, 0.05], 0, 10, 0)
            + _samples([0.8, 0.2], 0, 8, 2)
            + _samples([0.6, 0.4], 0, 2, 8)
        )
        assert calibration.threshold_for(samples, 0.9) == {
            "p": 0.8,
            "samples": 20,
            "accuracy": 0.9,
            "lowest_p": False,
        }
        assert calibration.threshold_for(samples, 1.0)["p"] == pytest.approx(0.95)
        assert calibration.threshold_for(samples, 0.5) == {
            "p": 0.6,
            "samples": 30,
            "accuracy": 0.6667,
            "lowest_p": True,
        }

    def test_the_reported_cut_is_the_exact_lowest_p(self):
        samples = _samples([0.80004, 0.19996], 0, 10, 0) + _samples([0.79996, 0.20004], 0, 0, 10)
        assert calibration.threshold_for(samples, 0.5)["p"] == 0.79996

    def test_no_cut_meets_the_target_without_enough_support(self):
        few = _samples([0.95, 0.05], 0, calibration.MIN_SUPPORT - 1, 0)
        assert calibration.threshold_for(few, 0.9) is None


class TestTheVector:
    @pytest.mark.parametrize("vector", [(0.8, 0.8), (0.3, 0.3)])
    def test_a_vector_that_does_not_sum_to_one_is_no_sample(self, vector):
        rows = _round_trip([_decision("t1", [0.5, 0.5], 0), _verdict("t1", "right")])
        rows[0]["answers"]["q"].update({"p": vector[0], "probs": list(vector)})
        assert calibration.samples_from_rows(rows) == []

    @pytest.mark.parametrize("vector", [[0.33, 0.33, 0.33], [0.17] * 6, [0.14] * 7])
    def test_a_vector_rounded_to_two_decimals_is_a_sample(self, vector):
        rows = _round_trip([_decision("t1", vector, 0), _verdict("t1", "right")])
        assert len(calibration.samples_from_rows(rows)) == 1


class TestReport:
    def test_a_point_with_too_few_labels_is_counted_but_not_fitted(self):
        samples = _samples([0.9, 0.1], 0, 5, 5, point="skills.select")
        assert calibration.report(samples) == {
            "skills.select": {"": {"": {"samples": 10, "fitted": False}}}
        }

    def test_points_are_fitted_separately(self):
        samples = _samples([0.9, 0.1], 0, 60, 40, point="a") + _samples(
            [0.6, 0.4], 0, 95, 5, point="b"
        )
        result = calibration.report(samples, targets=(0.8,))
        assert result["a"][""][""]["temperature"] > 1.0 > result["b"][""][""]["temperature"]
        assert result["a"][""][""]["thresholds"] == {"0.8": None}
        assert result["b"][""][""]["thresholds"]["0.8"]["p"] == pytest.approx(0.6)
        assert (
            result["a"][""][""]["temperature_at_bound"]
            is result["b"][""][""]["temperature_at_bound"]
            is False
        )
        assert result["a"][""][""]["ece_at_temperature"] < result["a"][""][""]["ece"]

    def test_targets_that_format_alike_keep_their_own_keys(self):
        samples = _samples([0.9, 0.1], 0, 40, 10, point="p")
        result = calibration.report(samples, targets=(0.8, 0.8000001))
        thresholds = result["p"][""][""]["thresholds"]
        assert set(thresholds) == {"0.8", "0.8000001"}
        assert thresholds["0.8"]["accuracy"] == 0.8
        assert thresholds["0.8000001"] is None

    def test_one_point_s_models_are_fitted_separately(self):
        rows = []
        for index in range(60):
            rows += [
                _decision(f"a{index}", [0.9, 0.1], 0, model="m1"),
                _verdict(f"a{index}", "right" if index % 5 else "wrong"),
                _decision(f"b{index}", [0.9, 0.1], 0, model="m2"),
                _verdict(f"b{index}", "right" if index % 2 else "wrong"),
            ]
        result = calibration.report(calibration.samples_from_rows(_round_trip(rows)))
        assert set(result["model.route"]) == {"m1", "m2"}
        m1, m2 = result["model.route"]["m1"][""], result["model.route"]["m2"][""]
        assert (m1["samples"], m1["accuracy"]) == (60, 0.8)
        assert (m2["samples"], m2["accuracy"]) == (60, 0.5)
        assert m1["temperature"] < m2["temperature"]

    def test_one_alias_s_backing_models_are_grouped_separately(self):
        rows = []
        for index in range(30):
            for provider_model in ("jev-1.13", "jev-1.14", None):
                turn_id = f"{provider_model}-{index}"
                rows += [
                    _decision(
                        turn_id, [0.9, 0.1], 0, model="jev-latest", provider_model=provider_model
                    ),
                    _verdict(turn_id, "right"),
                ]
        result = calibration.report(calibration.samples_from_rows(_round_trip(rows)))
        backing = result["model.route"]["jev-latest"]
        assert set(backing) == {"jev-1.13", "jev-1.14", ""}
        assert all(entry == {"samples": 30, "fitted": False} for entry in backing.values())

    def test_a_fit_pinned_to_the_range_is_flagged(self):
        result = calibration.report(_samples([0.6, 0.4], 0, 50, 0, point="p"))
        assert result["p"][""][""]["temperature"] == pytest.approx(calibration.TEMPERATURE_RANGE[0])
        assert result["p"][""][""]["temperature_at_bound"] is True

    def test_a_flat_loss_keeps_temperature_one(self):
        result = calibration.report(_samples([0.5, 0.5], 0, 30, 20, point="p"))
        assert result["p"][""][""]["temperature"] == 1.0
        assert result["p"][""][""]["temperature_at_bound"] is False

    def test_main_prints_the_report_as_json(self, home, capsys):
        for index in range(3):
            assert log_mod.append(_decision(f"t{index}", [0.6, 0.4], 0, model="m1"))
            assert log_mod.append(_verdict(f"t{index}", "right"))
        assert calibration.main(["--min-samples", "2", "--target", "0.9"]) == 0
        printed = json.loads(capsys.readouterr().out)
        assert printed["model.route"]["m1"][""]["samples"] == 3
        assert printed["model.route"]["m1"][""]["fitted"] is True
        assert printed["model.route"]["m1"][""]["thresholds"] == {"0.9": None}

    @pytest.mark.parametrize(
        "argv", [["--target", "0"], ["--target", "1.5"], ["--min-samples", "0"]]
    )
    def test_main_refuses_an_out_of_range_argument(self, home, argv):
        with pytest.raises(SystemExit):
            calibration.main(argv)
