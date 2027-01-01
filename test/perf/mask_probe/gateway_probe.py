"""One tree, one test gateway: 5 reads of one 22 MB artifact at once, with a health probe.

usage: gateway_probe.py TREE_SRC RUN_DIR PORT
Seeds a made-up 22 MB page (a fake credential at its end) into a fresh home, starts
`gateway --headless --no-crons --test-mode` on loopback, sends 5 GET /api/artifacts/<slug>
at once through the agent's client (timeout 600 s) while a thread times GET /api/health
every 100 ms, prints one summary line, and stops the gateway by its own pid. The
gateway's log stays in RUN_DIR: it holds the sign-in token and is never printed.
"""

from __future__ import annotations

import hashlib
import os
import socket
import subprocess
import sys
import threading
import time

SLUG = "big-made-up-page"
HERE = os.path.dirname(os.path.abspath(__file__))


def port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def child_env(src: str, run: str, port: int) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("KIROCREW_")}
    env.update(
        HOME=f"{run}/home",
        KIROCREW_HOME=f"{run}/home/crew",
        KIROCREW_SCRATCH=f"{run}/scratch",
        PYTHONPATH=f"{src}:{HERE}",
        KIROCREW_PORT=str(port),
    )
    return env


SEED = """
from repro import make_doc
from kiro_crew.artifacts import get_default_store
import os
body = make_doc("mix", int(float(os.environ.get("MP_MB", "22")) * 1_000_000)) + "\\naws_secret_access_key = " + "Qx7" * 13 + "Z\\n"
get_default_store().create(name="Big made-up page", content=body, slug="big-made-up-page", kind="html")
print(len(body))
"""

READ = """
import hashlib, sys, threading, time
from kiro_crew import mcp_core
worst, probes, stop = [0.0], [0], threading.Event()
def probe():
    while not stop.is_set():
        t = time.perf_counter()
        mcp_core._get("/api/health", timeout=120)
        worst[0] = max(worst[0], time.perf_counter() - t)
        probes[0] += 1
        time.sleep(0.1)
results = []
def one():
    t = time.perf_counter()
    d = mcp_core._get("/api/artifacts/big-made-up-page", timeout=600)
    body = d.get("content") or ""
    results.append((time.perf_counter() - t, hashlib.sha256(body.encode("utf-8", "surrogatepass")).hexdigest()[:16],
                    "Qx7Qx7" not in body, bool(body), d.get("error", "")))
p = threading.Thread(target=probe, daemon=True); p.start()
t0 = time.perf_counter()
ths = [threading.Thread(target=one) for _ in range(5)]
for t in ths: t.start()
for t in ths: t.join()
stop.set(); p.join(5)
r = sorted(results)
print(f"wall={time.perf_counter() - t0:.1f}s reads={[round(x[0], 1) for x in r]} "
      f"health_worst={worst[0] * 1000:.0f}ms probes={probes[0]} sha256={sorted({x[1] for x in r})} "
      f"masked={all(x[2] for x in r)} content={all(x[3] for x in r)} errors={[x[4] for x in r if x[4]]}")
"""


def main() -> None:
    src, run, port = sys.argv[1], sys.argv[2], int(sys.argv[3])
    assert port != 7776
    assert not port_open(port), f"port {port} is busy"
    os.makedirs(f"{run}/home/crew")
    os.makedirs(f"{run}/scratch")
    env = child_env(src, run, port)
    py = sys.executable
    seeded = subprocess.run([py, "-c", SEED], env=env, capture_output=True, text=True, check=True)
    log = open(f"{run}/gateway.log", "w", encoding="utf-8")  # noqa: SIM115
    cmd = [py, "-m", "kiro_crew", "gateway", "--headless", "--no-crons", "--test-mode",
           "--port", str(port)]
    t0 = time.monotonic()
    proc = subprocess.Popen(cmd, env=env, stdout=log, stderr=subprocess.STDOUT, cwd=run)
    try:
        while not port_open(port):
            if proc.poll() is not None or time.monotonic() - t0 > 300:
                raise SystemExit(f"gateway did not start (rc={proc.poll()})")
            time.sleep(1)
        time.sleep(20)  # let start-up work settle
        load = os.getloadavg()[0]
        out = subprocess.run([py, "-c", READ], env=env, capture_output=True, text=True,
                             timeout=900, check=False)
        line = out.stdout.strip().splitlines()[-1] if out.stdout.strip() else f"read failed rc={out.returncode}"
        print(f"gateway seeded={seeded.stdout.strip()} load_at_start={load:.1f} {line}")
    finally:
        proc.terminate()
        try:
            proc.wait(30)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        log.close()


if __name__ == "__main__":
    main()
