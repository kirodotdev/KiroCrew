"""Write a backend shard pin file from measured CI test times.

``scripts.ci_file_shards`` gives a file to a shard by hashing its path, which
evens out the file COUNT per shard but not the test TIME: a few heavy files
landing together make one shard minutes slower than the rest, and the run waits
for it. This script reads the ``<platform>-pytest-progress-<N>`` artifacts that
``ci.yml``'s Backend Tests (``linux``) and Backend Tests (Windows) (``windows``)
upload, sums each file's setup/call/teardown seconds, and pins the heaviest
files to shards so the totals come out even. Every other file keeps its hash
shard, and the pin file only ever changes WHICH shard owns a file, never whether
it is collected. Each platform has its own pin file because a file's share of
the time differs between them.

Refresh one from several green runs (the artifacts are kept 7 days)::

    gh run download <run-id> -p 'linux-pytest-progress-*' -D <dir>/<run-id>
    python scripts/ci_file_shard_pins.py <dir>/<run-id> [<dir>/<run-id> ...]

    gh run download <run-id> -p 'windows-pytest-progress-*' -D <dir>/<run-id>
    python scripts/ci_file_shard_pins.py --platform windows <dir>/<run-id> [...]

``scripts/ci_file_shard_pins_refresh.py`` makes both platforms' plans every
week from pull-request runs, and rewrites a pin file and its weights file only
past a bar.

Each file's weight is its median share of a run's total test time, scaled by the
median total, so one slow runner does not dominate. Pins are placed heaviest
first onto the shard whose load (hashed files plus pins so far) is lowest.

``--every-file`` plans every file that has a measured weight instead of the
``--pins`` heaviest. The hashed remainder is what leaves the shards uneven: on
12 green main runs (2026-11-18), planned from 11 and replayed on the one held
out, the heaviest shard's test seconds were 1.07x the mean with 800 pins and
1.02x with every file planned (Linux; 1.06x and 1.02x on Windows). A file with
no weight (new, or measured in under half the runs) still keeps its hash shard:
the lightest-shard rule would put every such file on the same shard.

The same run also writes the platform's weights file, the measured seconds of
every file with a weight, next to the pin file. ``scripts.ci_file_shards`` reads
it to spread a ``--file-shard-targets`` list across the shards: the pins say
where a file runs in the full suite, which says nothing about a subset. With
no targets list it places every listed file the same way, which is how the
macOS lane plans a shard count no pin file is made for. A
custom ``--out`` writes no weights file unless ``--weights-out`` names one, so a
trial plan cannot overwrite the checked-in weights.
"""

from __future__ import annotations

import argparse
import heapq
import json
import statistics
import sys
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Only when it is missing: a test process has the root behind ``test/`` already.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.ci_file_shards import DEFAULT_WEIGHTS, hash_shard  # noqa: E402

DEFAULT_OUT = {
    "linux": ROOT / "scripts" / "ci_file_shard_pins.txt",
    "windows": ROOT / "scripts" / "ci_file_shard_pins_windows.txt",
}
DEFAULT_SHARDS = 8
DEFAULT_PINS = 800


def run_seconds(run_dir: Path, platform: str = "linux") -> dict[str, float]:
    """Sum per-file test-phase seconds over every shard and worker of one run."""
    seconds: defaultdict[str, float] = defaultdict(float)
    pattern = f"{platform}-pytest-progress-*/*.jsonl"
    files = sorted(run_dir.glob(pattern))
    if not files:
        raise SystemExit(f"{run_dir}: no {pattern} files")
    for path in files:
        add_seconds(path.read_text(encoding="utf-8").splitlines(), seconds)
    return seconds


def add_seconds(lines: Iterable[str], seconds: defaultdict[str, float]) -> None:
    """Add one progress file's per-file test-phase seconds to ``seconds``."""
    for line in lines:
        record = json.loads(line)
        if record.get("event") == "phase_end" and "module" in record:
            seconds[record["module"]] += float(record["elapsed"])


def weights(runs: list[dict[str, float]]) -> dict[str, float]:
    totals = [sum(run.values()) for run in runs]
    scale = statistics.median(totals)
    names = set().union(*runs)
    return {
        name: statistics.median(run.get(name, 0.0) / total for run, total in zip(runs, totals))
        * scale
        for name in names
    }


def place(weight: dict[str, float], shards: int, pins: int) -> dict[str, int]:
    """Pin the ``pins`` heaviest files, heaviest first, onto the lightest shard."""
    order = sorted(weight, key=lambda name: (-weight[name], name))
    load = [0.0] * (shards + 1)
    for name in order[pins:]:
        load[hash_shard(name, shards)] += weight[name]
    heap = [(load[shard], shard) for shard in range(1, shards + 1)]
    heapq.heapify(heap)
    owners = {}
    for name in order[:pins]:
        total, shard = heapq.heappop(heap)
        owners[name] = shard
        heapq.heappush(heap, (total + weight[name], shard))
    return owners


def pin_lines(owners: dict[str, int], runs: int, shards: int) -> list[str]:
    """The pin file: a header, then one ``<shard> <path>`` line per pinned file."""
    lines = [
        "# Generated by scripts/ci_file_shard_pins.py; regenerate rather than edit.",
        f"# From {runs} run(s). Each listed file runs on the shard named; every",
        "# other file keeps its path-hash shard (scripts/ci_file_shards.py).",
        f"# shards: {shards}",
    ]
    return lines + [f"{owners[name]} {name}" for name in sorted(owners)]


def weight_lines(weight: dict[str, float], runs: int) -> list[str]:
    """The weights file: one ``<seconds> <path>`` line per file that has a weight."""
    lines = [
        "# Generated by scripts/ci_file_shard_pins.py; regenerate rather than edit.",
        f"# From {runs} run(s). Each line is a file's measured test seconds (setup, call",
        "# and teardown, summed over workers). scripts/ci_file_shards.py spreads a",
        "# --file-shard-targets list by them; a file not listed gets the median.",
    ]
    # A weight that rounds to no time at all says nothing; leave it to the median.
    rows = ((name, f"{value:.3f}") for name, value in sorted(weight.items()))
    return lines + [f"{text} {name}" for name, text in rows if float(text) > 0]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("runs", nargs="+", type=Path, help="one directory per downloaded run")
    parser.add_argument("--shards", type=int, default=DEFAULT_SHARDS)
    parser.add_argument("--pins", type=int, default=DEFAULT_PINS)
    parser.add_argument(
        "--every-file",
        action="store_true",
        help="plan every file with a measured weight, not only the --pins heaviest",
    )
    parser.add_argument("--platform", choices=sorted(DEFAULT_OUT), default="linux")
    parser.add_argument("--out", type=Path, default=None, help="default: the platform's pin file")
    parser.add_argument(
        "--weights-out",
        type=Path,
        default=None,
        help="default: the platform's weights file, or none when --out is given",
    )
    parser.add_argument("--root", type=Path, default=ROOT, help="checkout the pins are for")
    args = parser.parse_args(argv)
    out = args.out or DEFAULT_OUT[args.platform]
    runs = [run_seconds(path, args.platform) for path in args.runs]
    # A file measured on an older main but since moved or deleted would only be
    # a dead pin; leave it out so the pins describe this checkout.
    weight = {name: value for name, value in weights(runs).items() if (args.root / name).is_file()}
    pins = sum(value > 0 for value in weight.values()) if args.every_file else args.pins
    owners = place(weight, args.shards, pins)
    load = [0.0] * (args.shards + 1)
    for name, value in weight.items():
        load[owners.get(name, hash_shard(name, args.shards))] += value
    lines = pin_lines(owners, len(runs), args.shards)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    loads = ", ".join(f"{value:.0f}" for value in load[1:])
    print(f"pinned {len(owners)} of {len(weight)} files; predicted worker-seconds: {loads}")
    weights_out = args.weights_out
    if weights_out is None and args.out is None:
        weights_out = DEFAULT_WEIGHTS[args.platform]
    if weights_out is not None:
        rows = weight_lines(weight, len(runs))
        weights_out.write_text("\n".join(rows) + "\n", encoding="utf-8")
        print(f"wrote {len(rows) - 4} file weights to {weights_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
