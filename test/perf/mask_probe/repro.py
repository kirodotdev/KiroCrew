"""Time the artifact redaction on synthetic documents and measure GIL starvation.

usage: repro.py KIND SIZE_MB [CALLS] [--profile]
KIND: html | b64 | js
"""

from __future__ import annotations

import base64
import random
import sys
import threading
import time


def make_doc(kind: str, size: int) -> str:
    rnd = random.Random(7)
    parts: list[str] = ["<!doctype html><html><head><meta charset='utf-8'><title>Guide</title>"]
    total = len(parts[0])
    words = ("the quick brown fox jumps over a lazy dog settings chat bot memory "
             "open click press save panel button agent crew guide step").split()
    i = 0
    while total < size:
        i += 1
        if kind == "html":
            para = " ".join(rnd.choice(words) for _ in range(60))
            chunk = (f"<section id='s{i}'><h2>Step {i}</h2><p class='x'>{para}</p>"
                     f"<table><tr><td>{i}</td><td>{para[:40]}</td></tr></table></section>\n")
        elif kind == "b64":
            raw = rnd.randbytes(300_000)
            chunk = (f"<h3>Shot {i}</h3><img alt='shot {i}' src='data:image/png;base64,"
                     f"{base64.b64encode(raw).decode()}'>\n")
        elif kind == "js":
            body = ";".join(
                f"var a{i}_{k}=function(e,t){{return e.{rnd.choice(words)}(t,\"{rnd.choice(words)}\")+{k}}}"
                for k in range(200)
            )
            chunk = f"<script>{body}</script>" if i % 50 == 0 else body + ";"
        elif kind == "mix":
            # A guide page as an agent writes one: prose with non-ASCII, a JSON blob with
            # escapes in a script, minified JS with string escapes, a screenshot.
            para = " ".join(rnd.choice(words) for _ in range(40)) + " 设置 → 聊天 ✓"
            data = ",".join(
                f'{{"id":{k},"title":"Step {k} \\"{rnd.choice(words)}\\"","body":"line\\nnext \\u4e2d"}}'
                for k in range(40)
            )
            js = ";".join(f'var s{k}="a\\"b\\\\c\\n{rnd.choice(words)}"' for k in range(40))
            img = base64.b64encode(rnd.randbytes(30_000)).decode() if i % 3 == 0 else ""
            chunk = (f"<section><h2>Step {i}</h2><p>{para} [see note]</p>"
                     f"<script type='application/json'>[{data}]</script><script>{js}</script>"
                     + (f"<img src='data:image/png;base64,{img}'>" if img else "") + "</section>\n")
        else:
            raise SystemExit("kind?")
        parts.append(chunk)
        total += len(chunk)
    parts.append("</html>")
    return "".join(parts)[:size]


class Ticker(threading.Thread):
    """Wakes every 10 ms; records the longest gap between wakes."""

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.max_gap = 0.0
        self.stop = False

    def run(self) -> None:
        last = time.perf_counter()
        while not self.stop:
            time.sleep(0.01)
            now = time.perf_counter()
            self.max_gap = max(self.max_gap, now - last - 0.01)
            last = now


def main() -> None:
    kind, mb = sys.argv[1], float(sys.argv[2])
    calls = int(sys.argv[3]) if len(sys.argv) > 3 and sys.argv[3].isdigit() else 1
    profile = "--profile" in sys.argv
    doc = make_doc(kind, int(mb * 1_000_000))
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls

    def one() -> tuple[float, float, str]:
        t0 = time.perf_counter()
        a, _ = redact_exfiltration_urls(doc)
        t1 = time.perf_counter()
        b, _ = redact_credentials(a)
        t2 = time.perf_counter()
        return t1 - t0, t2 - t1, b

    if profile:
        import cProfile
        import pstats
        pr = cProfile.Profile()
        pr.enable()
        one()
        pr.disable()
        pstats.Stats(pr).sort_stats("cumulative").print_stats(40)
        return
    tick = Ticker()
    tick.start()
    t0 = time.perf_counter()
    if calls == 1:
        ex, cr, out = one()
        print(f"kind={kind} mb={mb} exfil={ex:.2f}s cred={cr:.2f}s changed={out != doc}")
    else:
        res: list = []
        ths = [threading.Thread(target=lambda: res.append(one())) for _ in range(calls)]
        for t in ths:
            t.start()
        for t in ths:
            t.join()
        same = len({r[2] for r in res}) == 1
        print(f"kind={kind} mb={mb} calls={calls} per_call={[round(r[0]+r[1],1) for r in res]} same={same}")
    tick.stop = True
    print(f"wall={time.perf_counter()-t0:.2f}s max_ticker_gap={tick.max_gap*1000:.0f}ms")


if __name__ == "__main__":
    main()
