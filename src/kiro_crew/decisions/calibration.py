from __future__ import annotations

import argparse
import json
import math
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

from kiro_crew.bounded_read import bounded_read
from kiro_crew.config.paths import peek_data_home
from kiro_crew.decisions import log as _log

MIN_SAMPLES = 50
MIN_SUPPORT = 10
DEFAULT_TARGETS = (0.8,)
WHOLE_STRIP_POINTS = frozenset({"compaction.keep", "memory.recall", "nudge.wake"})
BIN_EDGES = (0.0, 0.5, 0.7, 0.8, 0.9, 0.95, 0.99, 1.0)
TEMPERATURE_RANGE = (0.05, 20.0)
_GRID_STEPS = 64
_REFINE_STEPS = 60
PROBABILITY_FLOOR = 1e-6


@dataclass(frozen=True)
class Sample:
    point: str
    probabilities: tuple[float, ...]
    chosen: int
    correct: bool
    model: str = ""
    provider_model: str = ""

    @property
    def p(self) -> float:
        return self.probabilities[self.chosen]


def read_rows(directory: Path | None = None) -> Iterator[dict[str, Any]]:
    root = directory if directory is not None else peek_data_home() / "decisions"
    try:
        with os.scandir(root) as listing:
            names = sorted(
                entry.name
                for entry in listing
                if _log._DAY_FILE_RE.match(entry.name) and entry.is_file(follow_symlinks=False)
            )
    except OSError:
        return
    for name in names:
        try:
            with open(root / name, encoding="utf-8", errors="replace") as handle:
                lines = bounded_read(handle, _log.MAX_FILE_BYTES + 1).split("\n")
        except OSError:
            continue
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                yield row


def _decision_sample(
    row: dict[str, Any],
) -> tuple[str, str, str, str, tuple[float, ...], int] | None:
    point = row.get("point")
    turn_id = row.get("turn_id")
    answers = row.get("answers")
    if not isinstance(point, str) or not point or point in WHOLE_STRIP_POINTS:
        return None
    if not isinstance(turn_id, str) or not turn_id:
        return None
    if row.get("error") is not None or not isinstance(answers, dict) or len(answers) != 1:
        return None
    (answer,) = answers.values()
    if not isinstance(answer, dict):
        return None
    vector = _log._probabilities_json(answer.get("probs"))
    p = answer.get("p")
    if vector is None or len(vector) < 2 or isinstance(p, bool) or not isinstance(p, (int, float)):
        return None
    try:
        chosen = vector.index(float(p))
    except (ValueError, OverflowError):
        return None
    model = row.get("model")
    provider_model = row.get("provider_model")
    return (
        turn_id,
        point,
        model if isinstance(model, str) else "",
        provider_model if isinstance(provider_model, str) else "",
        tuple(vector),
        chosen,
    )


def samples_from_rows(rows: Iterable[dict[str, Any]]) -> list[Sample]:
    decisions: dict[str, tuple[str, str, str, tuple[float, ...], int]] = {}
    verdicts: dict[str, bool | None] = {}
    escalated: set[str] = set()
    for row in rows:
        kind = row.get("kind")
        if kind is None:
            row_turn = row.get("turn_id")
            if row.get("escalated_from") and isinstance(row_turn, str) and row_turn:
                escalated.add(row_turn)
            found = _decision_sample(row)
            if found is not None:
                turn_id, point, model, provider_model, vector, chosen = found
                decisions[turn_id] = (point, model, provider_model, vector, chosen)
        elif kind == "feedback" and row.get("side") == "jev":
            labelled = row.get("turn_id")
            if isinstance(labelled, str) and labelled:
                verdict = row.get("verdict")
                if verdict in _log.FEEDBACK_VERDICTS:
                    verdicts[labelled] = verdict == "right"
                elif verdict is None and "verdict" in row:
                    verdicts[labelled] = None
    samples: list[Sample] = []
    for turn_id, correct in verdicts.items():
        decision = decisions.get(turn_id)
        if correct is None or decision is None or turn_id in escalated:
            continue
        point, model, provider_model, vector, chosen = decision
        samples.append(
            Sample(
                point=point,
                probabilities=vector,
                chosen=chosen,
                correct=correct,
                model=model,
                provider_model=provider_model,
            )
        )
    return samples


def _scaled_logits(sample: Sample, temperature: float) -> list[float]:
    return [math.log(max(value, PROBABILITY_FLOOR)) / temperature for value in sample.probabilities]


def _log_sum_exp(values: Sequence[float]) -> float:
    top = max(values)
    return top + math.log(math.fsum(math.exp(value - top) for value in values))


def scaled_probability(sample: Sample, temperature: float) -> float:
    logits = _scaled_logits(sample, temperature)
    top = max(logits)
    weights = [math.exp(logit - top) for logit in logits]
    return weights[sample.chosen] / sum(weights)


def negative_log_likelihood(samples: Sequence[Sample], temperature: float) -> float:
    total = 0.0
    for sample in samples:
        logits = _scaled_logits(sample, temperature)
        if sample.correct:
            kept = [logits[sample.chosen]]
        else:
            kept = logits[: sample.chosen] + logits[sample.chosen + 1 :]
        total -= _log_sum_exp(kept) - _log_sum_exp(logits)
    return total / len(samples)


def fit_temperature(samples: Sequence[Sample]) -> float:
    if not samples:
        return 1.0
    low, high = (math.log(bound) for bound in TEMPERATURE_RANGE)
    step = (high - low) / _GRID_STEPS
    grid = [low + step * index for index in range(_GRID_STEPS + 1)]
    losses = [negative_log_likelihood(samples, math.exp(x)) for x in grid]
    if max(losses) - min(losses) < 1e-12:
        return 1.0
    best = grid[losses.index(min(losses))]
    left, right = max(low, best - step), min(high, best + step)
    ratio = (math.sqrt(5.0) - 1.0) / 2.0
    for _ in range(_REFINE_STEPS):
        a = right - ratio * (right - left)
        b = left + ratio * (right - left)
        if negative_log_likelihood(samples, math.exp(a)) <= negative_log_likelihood(
            samples, math.exp(b)
        ):
            right = b
        else:
            left = a
    return math.exp((left + right) / 2.0)


def at_temperature_bound(temperature: float) -> bool:
    return any(abs(math.log(temperature) - math.log(bound)) < 1e-6 for bound in TEMPERATURE_RANGE)


def reliability(
    samples: Sequence[Sample], temperature: float | None = None
) -> tuple[list[dict[str, Any]], float]:
    scored = [
        (sample.p if temperature is None else scaled_probability(sample, temperature), sample)
        for sample in samples
    ]
    rows: list[dict[str, Any]] = []
    error = 0.0
    for index in range(len(BIN_EDGES) - 1):
        lower, upper = BIN_EDGES[index], BIN_EDGES[index + 1]
        last = index == len(BIN_EDGES) - 2
        members = [(q, s) for q, s in scored if lower <= q < upper or (last and q == upper)]
        if not members:
            continue
        mean_p = sum(q for q, _ in members) / len(members)
        accuracy = sum(1 for _, s in members if s.correct) / len(members)
        error += len(members) / len(scored) * abs(accuracy - mean_p)
        rows.append(
            {
                "from": lower,
                "to": upper,
                "samples": len(members),
                "mean_p": round(mean_p, 4),
                "accuracy": round(accuracy, 4),
            }
        )
    return rows, error


def threshold_for(samples: Sequence[Sample], target: float) -> dict[str, Any] | None:
    ordered = sorted(samples, key=lambda sample: sample.p, reverse=True)
    correct = 0
    found: dict[str, Any] | None = None
    for count, sample in enumerate(ordered, start=1):
        correct += 1 if sample.correct else 0
        boundary = count == len(ordered) or ordered[count].p < sample.p
        if boundary and count >= MIN_SUPPORT and correct / count >= target:
            found = {
                "p": sample.p,
                "samples": count,
                "accuracy": round(correct / count, 4),
                "lowest_p": count == len(ordered),
            }
    return found


def report(
    samples: Sequence[Sample],
    targets: Sequence[float] = DEFAULT_TARGETS,
    min_samples: int = MIN_SAMPLES,
) -> dict[str, Any]:
    groups: dict[tuple[str, str, str], list[Sample]] = {}
    for sample in samples:
        groups.setdefault((sample.point, sample.model, sample.provider_model), []).append(sample)
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for (point, model, provider_model), group in sorted(groups.items()):
        entry: dict[str, Any] = {"samples": len(group), "fitted": len(group) >= min_samples}
        if entry["fitted"]:
            raw_bins, raw_error = reliability(group)
            temperature = fit_temperature(group)
            _, fitted_error = reliability(group, temperature)
            entry.update(
                {
                    "accuracy": round(sum(1 for s in group if s.correct) / len(group), 4),
                    "ece": round(raw_error, 4),
                    "temperature": round(temperature, 4),
                    "temperature_at_bound": at_temperature_bound(temperature),
                    "ece_at_temperature": round(fitted_error, 4),
                    "bins": raw_bins,
                    "thresholds": {str(t): threshold_for(group, t) for t in targets},
                }
            )
        out.setdefault(point, {}).setdefault(model, {})[provider_model] = entry
    return out


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m kiro_crew.decisions.calibration")
    parser.add_argument("--dir", type=Path, default=None)
    parser.add_argument("--target", type=float, action="append", default=None)
    parser.add_argument("--min-samples", type=int, default=MIN_SAMPLES)
    args = parser.parse_args(argv)
    targets = tuple(args.target) if args.target else DEFAULT_TARGETS
    if any(not 0.0 < target <= 1.0 for target in targets) or args.min_samples < 1:
        parser.error("--target must be in (0, 1] and --min-samples at least 1")
    result = report(samples_from_rows(read_rows(args.dir)), targets, args.min_samples)
    sys.stdout.write(json.dumps(result, indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
