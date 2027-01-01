"""Main vs the one-pass design: N callers mask one large body from worker threads while
an event loop is timed every 10 ms.

usage: beforeafter2.py main|new KIND SIZE_MB CALLERS OUT_DIGEST_FILE
main: each caller runs the two passes itself (today's _serialize).
new: each caller goes through artifact_body_masking.masked_body.
Prints one pass alone, each caller's finish time, the loop's longest gap, and the
SHA-256 of the output (written to OUT_DIGEST_FILE so two runs can be compared).
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from repro import make_doc  # noqa: E402


def passes(text: str, token_param_prefixes: tuple[str, ...] | None = None) -> str:
    """The two passes _serialize runs; the prefix snapshot only where the new tree hands one."""
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls

    kw = {} if token_param_prefixes is None else {"token_param_prefixes": token_param_prefixes}
    out, _ = redact_exfiltration_urls(text, **kw)
    out, _ = redact_credentials(out, **kw)
    return out


def main() -> None:
    mode, kind, mb, n, digest_file = sys.argv[1:6]
    doc = make_doc(kind, int(float(mb) * 1_000_000))
    doc += "\naws_secret_access_key = " + "Qx7" * 13 + "Z\n"
    passes("warm up")
    t = time.perf_counter()
    alone = passes(doc)
    one_pass = time.perf_counter() - t
    if mode == "main":
        fn = passes
    else:
        from kiro_crew.artifact_body_masking import masked_body

        def fn(text: str) -> str:
            return masked_body(text, passes)

    async def run() -> tuple[list[float], float, set[str]]:
        worst = 0.0
        t0 = time.perf_counter()
        done_at: list[float] = []

        async def one() -> str:
            out = await asyncio.to_thread(fn, doc)
            done_at.append(time.perf_counter() - t0)
            return out

        tasks = [asyncio.create_task(one()) for _ in range(int(n))]
        while not all(x.done() for x in tasks):
            s = time.perf_counter()
            await asyncio.sleep(0.01)
            worst = max(worst, time.perf_counter() - s - 0.01)
        return done_at, worst, {x.result() for x in tasks}

    load = os.getloadavg()[0]
    done_at, worst, outs = asyncio.run(run())
    digest = hashlib.sha256(alone.encode("utf-8", "surrogatepass")).hexdigest()
    with open(digest_file, "w", encoding="utf-8") as fh:
        fh.write(digest + "\n")
    print(
        f"{mode} kind={kind} mb={mb} callers={n} load_at_start={load:.1f} "
        f"one_pass={one_pass:.1f}s done_at={[round(x, 1) for x in sorted(done_at)]} "
        f"longest_gap={worst * 1000:.0f}ms outputs_equal={outs == {alone}} "
        f"credential_masked={'Qx7Qx7' not in alone} sha256={digest[:16]}"
    )


if __name__ == "__main__":
    main()
