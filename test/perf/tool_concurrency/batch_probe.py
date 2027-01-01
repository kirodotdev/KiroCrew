"""PROBE (throwaway branch, never merged): what one model call costs for 1..20 questions.

Runs the gateway's own embedder (``LlamaCppEmbedder.embed_batch`` at interactive
priority) on recall-shaped questions (the query instruction plus a question, about
130 characters) and on bare questions (about 40), each batch size 10 times, first
alone and then beside 4 busy processes. Prints one JSON line per measurement, then a
check that a batch's vector equals the single call's, and the peak memory.

Usage: python batch_probe.py <model.gguf> <out.json>
"""

from __future__ import annotations

import json
import math
import multiprocessing
import os
import statistics
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from bench import QUESTIONS  # noqa: E402

SIZES = (1, 2, 4, 8, 20)
REPEATS = 10


def _busy(stop) -> None:
    x = 0
    while not stop.is_set():
        for i in range(200_000):
            x += i * i
    return None


def _cos(a, b) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb)


def _peak_rss_kb() -> dict:
    out = {}
    me = os.getpid()
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            status = (proc / "status").read_text()
        except OSError:
            continue
        fields = dict(line.split(":", 1) for line in status.splitlines() if ":" in line)
        ppid = int(fields.get("PPid", "0").strip())
        if int(proc.name) == me or ppid == me:
            out[f"{proc.name}:{fields.get('Name', '').strip()}"] = fields.get("VmHWM", "").strip()
    return out


def main() -> int:
    model, out_path = Path(sys.argv[1]), Path(sys.argv[2])
    from kiro_crew.embeddings import get_shared_embedder
    from kiro_crew.embeddings_settings import PRIORITY_INTERACTIVE, SESSION_QUERY_INSTRUCTION

    # The gateway's own shared embedder (same factory, settings and model file).
    emb = get_shared_embedder()
    print(
        json.dumps(
            {"backend": type(emb).__name__, "path": str(getattr(emb, "_model_path", ""))}
        ),
        flush=True,
    )
    load_started = time.perf_counter()
    while not emb.embed_batch(["warm up"], priority=PRIORITY_INTERACTIVE):
        if time.perf_counter() - load_started > 300:
            raise SystemExit("the model did not load in 300 s")
        time.sleep(0.5)
    print(json.dumps({"load_s": round(time.perf_counter() - load_started, 1)}), flush=True)
    tokenizer = None
    try:
        from kiro_crew._vendor.llama_cpp.llama import Llama

        tokenizer = Llama(model_path=str(model), vocab_only=True, verbose=False)
    except Exception as exc:  # noqa: BLE001 - probe: token counts are optional
        print(json.dumps({"tokenizer": f"{type(exc).__name__}: {exc}"[:200]}), flush=True)

    def tokens(text: str):
        if tokenizer is None:
            return None
        return len(tokenizer.tokenize(text.encode("utf-8"), add_bos=True, special=True))

    lines = []
    cursor = 0

    def take(n: int, recall: bool) -> list[str]:
        nonlocal cursor
        # Wraps around the 400: the backend itself keeps no cache of texts.
        picked = [QUESTIONS[(cursor + i) % len(QUESTIONS)] for i in range(n)]
        cursor += n
        return [SESSION_QUERY_INSTRUCTION + q for q in picked] if recall else picked

    def measure(label: str) -> None:
        for shape in ("recall", "bare"):
            for size in SIZES:
                ms = []
                toks = []
                for _ in range(REPEATS):
                    texts = take(size, shape == "recall")
                    started = time.perf_counter()
                    vectors = emb.embed_batch(texts, priority=PRIORITY_INTERACTIVE)
                    ms.append((time.perf_counter() - started) * 1000)
                    assert vectors and len(vectors) == size
                    if tokens(texts[0]) is not None:
                        toks.append(sum(tokens(t) for t in texts))
                line = {
                    "load": label,
                    "shape": shape,
                    "size": size,
                    "ms_p50": round(statistics.median(ms), 1),
                    "ms_max": round(max(ms), 1),
                    "ms_per_question": round(statistics.median(ms) / size, 1),
                    "tokens_per_call": round(statistics.median(toks), 1) if toks else None,
                }
                lines.append(line)
                print(json.dumps(line), flush=True)

    measure("alone")
    stop = multiprocessing.Event()
    busy = [multiprocessing.Process(target=_busy, args=(stop,)) for _ in range(4)]
    for proc in busy:
        proc.start()
    time.sleep(1.0)
    try:
        measure("4 busy")
    finally:
        stop.set()
        for proc in busy:
            proc.join(10)

    # A question's vector from a batch against the same question alone.
    texts = [SESSION_QUERY_INSTRUCTION + q for q in QUESTIONS[380:400]]
    batched = []
    for start in range(0, 20, 8):
        batched += emb.embed_batch(texts[start : start + 8], priority=PRIORITY_INTERACTIVE)
    singles = [emb.embed_batch([t], priority=PRIORITY_INTERACTIVE)[0] for t in texts]
    cosines = [_cos(a, b) for a, b in zip(batched, singles)]
    diffs = [max(abs(x - y) for x, y in zip(a, b)) for a, b in zip(batched, singles)]
    same = {
        "cosine_min": min(cosines),
        "largest_abs_diff": max(diffs),
        "peak_rss": _peak_rss_kb(),
    }
    print(json.dumps(same), flush=True)
    out_path.write_text(json.dumps({"rows": lines, "same": same}, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
