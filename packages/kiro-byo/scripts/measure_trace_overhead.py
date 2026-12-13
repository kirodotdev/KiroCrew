"""Measure RuntimeTraceStore.record() overhead for each trace mode/sink.

``total_ms`` is wall-clock time for every ``record()`` call plus the final
flush.  ``p50_ms``/``p95_ms`` describe individual ``record()`` calls, so they
show the hot-path cost the async sink removes.  The script uses a temporary
trace file unless ``--path`` is supplied and has no runtime side effects.

Examples::

    python scripts/measure_trace_overhead.py --mode off --count 200
    python scripts/measure_trace_overhead.py --mode metadata --count 200
    python scripts/measure_trace_overhead.py --mode full --count 200 --content
    python scripts/measure_trace_overhead.py --mode metadata --sink sync
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from kiro_byo.diagnostics.runtime_trace import RuntimeTraceStore  # noqa: E402


def _percentile(samples_ms: list[float], quantile: float) -> float:
    """Nearest-rank percentile; 0.0 for an empty sample set."""
    if not samples_ms:
        return 0.0
    ordered = sorted(samples_ms)
    index = min(len(ordered) - 1, max(0, int(round(quantile * (len(ordered) - 1)))))
    return ordered[index]


def run(
    *,
    mode: str,
    count: int,
    with_content: bool,
    sink: str,
    path: Path,
) -> dict[str, object]:
    os.environ["KIRO_BYO_RUNTIME_TRACE"] = mode
    os.environ["KIRO_BYO_TRACE_SINK"] = sink
    store = RuntimeTraceStore(path, max_records=max(100, count))
    content = (
        {"prompt": "benchmark prompt " * 20, "result": "ok " * 40}
        if with_content else None
    )

    samples_ms: list[float] = []
    started = time.perf_counter()
    for seq in range(count):
        data = {
            "seq": seq,
            "session_id": f"s{seq % 16}",
            "provider": "benchmark",
            "model": "bench-model",
        }
        begin = time.perf_counter()
        store.record(
            "acp.outbound",
            session_id=f"s{seq % 16}",
            data=data,
            content=content,
        )
        samples_ms.append((time.perf_counter() - begin) * 1000.0)
    flushed = store.flush(timeout=10.0)
    total_ms = (time.perf_counter() - started) * 1000.0

    return {
        "mode": mode,
        "sink": sink,
        "records": count,
        "with_content": with_content,
        "total_ms": round(total_ms, 3),
        "p50_ms": round(_percentile(samples_ms, 0.50), 6),
        "p95_ms": round(_percentile(samples_ms, 0.95), 6),
        "file_bytes": path.stat().st_size if path.exists() else 0,
        "dropped": store.dropped,
        "flush_ok": flushed,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Measure Kiro BYO runtime trace write overhead.",
    )
    parser.add_argument(
        "--mode", choices=("off", "metadata", "full"), default="metadata",
        help="KIRO_BYO_RUNTIME_TRACE mode (default: metadata)",
    )
    parser.add_argument(
        "--count", type=int, default=200,
        help="number of acp.outbound records to emit (default: 200)",
    )
    parser.add_argument(
        "--content", action="store_true",
        help="attach prompt/result content to each record",
    )
    parser.add_argument(
        "--sink", choices=("async", "sync"), default="async",
        help="KIRO_BYO_TRACE_SINK write path (default: async)",
    )
    parser.add_argument(
        "--path", type=Path, default=None,
        help="trace file path (default: a temporary file)",
    )
    args = parser.parse_args(argv)

    options = {
        "mode": args.mode,
        "count": max(1, args.count),
        "with_content": args.content,
        "sink": args.sink,
    }
    if args.path is not None:
        result = run(**options, path=args.path)
    else:
        with tempfile.TemporaryDirectory(prefix="kiro-trace-bench-") as root:
            result = run(**options, path=Path(root) / "events.jsonl")
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
