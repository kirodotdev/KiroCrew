#!/usr/bin/env python3
"""Measure a local decision preset's peak memory and answer times on Kiro Crew's own requests.

``decisions.local_models.LOCAL_MODELS`` declares, per preset, ``peak_ram_gb`` (the
card recommends a preset from four times it) and ``p50_secs`` / ``p95_secs`` (the
median also raises the local spec's ``latency_ms``, which decides whether a browser
step asks for a pick or a check). This script is how those figures are measured
and re-checked on another host. Plumb-4B's ``peak_ram_gb`` is the exception: it is
its launcher's ``FLOAT32_PEAK_BYTES``, the most it loads on any host, and the peak
printed here is whatever dtype this host's launcher loaded.

It starts the preset's launcher from ``decisions/local_servers/`` in an environment
built from the preset's lock, sends every request below once to warm it, then
``--reps`` more times one at a time, and prints the median and 95th percentile per
point and over all of them, and the server's peak resident memory (``VmHWM``,
which includes the load). Each request is built by the code that sends it:

- ``skills.select``: ``skills_select._ask_one`` with ten skills plus the none option,
- ``model.route`` and ``message.steer``: each point's ``build_state`` and
  ``questions``, at the shipped history budget of 0,
- ``memory.recall``: ``build_state`` and ``build_questions`` at
  ``LOCAL_MAX_CANDIDATES``,
- ``browser.step``: ``BrowserDecisions._pick`` and ``_verify`` (text checks) on two
  synthetic pages read through the real ``_snapshot``,

and put on the wire by ``impl_systemone._to_wire``. A request that fails or answers
anything but a JSON object stops the run. Each run writes the server log to a new
``measure-<id>-*.server.log`` in the current directory and prints its path.
``--servers`` points at another directory holding the launcher, such as a copy whose
dtype choice is changed to measure the dtype another host would load. Linux only
(``VmHWM``).

Usage, from the repository root, with the preset's environment and weights (the
runtime keeps the environment under the data home's ``run/decisions/<id>/env/`` and
the weights under its ``decisions/models/<id>/<revision>/``)::

    PYTHONPATH=src python3 scripts/measure_local_presets.py laya \\
        --python <data home>/run/decisions/laya/env/bin/python \\
        --weights <data home>/decisions/models/laya/<revision> --reps 3
"""

from __future__ import annotations

import argparse
import asyncio
import functools
import json
import math
import os
import secrets
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

from kiro_crew.browser_harness import decide as browser_decide
from kiro_crew.decisions import local_models, local_runtime
from kiro_crew.decisions.impl_systemone import _to_wire
from kiro_crew.decisions.points import memory_recall, message_steer, model_route, skills_select
from kiro_crew.loopback_http import build_loopback_opener

SERVERS = Path(local_models.__file__).with_name("local_servers")
HEALTH_WAIT_S = 900.0
REQUEST_TIMEOUT_S = 300.0
_DIRECT = build_loopback_opener()

Captured = tuple[dict[str, Any], list[Any]]

SKILLS = [
    ("code-review", "Use when reviewing a folder, repo, diff or PR, or addressing PR feedback."),
    ("cost-estimation", "Estimates what a cloud architecture costs per month."),
    ("docx-conversion", "Converts Word (.docx) files to and from Markdown with pandoc."),
    ("database-design", "Designs tables and indexes from access patterns."),
    ("git-workflow", "Writes commit messages, splits commits, names branches, finds a commit."),
    ("diagram", "Draws a diagram from a description of a system or a flow."),
    ("threat-modeling", "Lists the security threats of a design with STRIDE."),
    ("short-url", "Makes a short link from a long URL."),
    ("incident-writeup", "Writes a post-incident report with a timeline and root cause."),
    ("estimate-tokens", "Estimates how many tokens a file or a paste takes."),
]
MENU_MESSAGES = [
    "Can you look over the diff on my branch before I open the PR and flag anything risky?",
    "What would this run per month: two large instances, a load balancer and 500 GB of storage?",
    "Here is the design doc as a Word file, turn it into markdown so I can edit it in the repo.",
    "I need a table for orders keyed so I can list a customer's orders by date.",
    "Split my last big commit into three smaller ones and write decent messages for each.",
    "Draw the request flow from the API through the workers to the queue as a diagram.",
    "Before the security review, walk through what could go wrong with this new upload endpoint.",
    "This dashboard link is 600 characters long, give me something short I can paste in chat.",
    "Yesterday's outage needs a writeup with the timeline, root cause and action items.",
    "How many tokens will these three source files take if I paste them into the model?",
    "What time is it in Tokyo right now?",
    "Rename the variable foo to request_count in utils.py.",
]
ROUTE_MESSAGES = [
    "What does the -n flag do in grep?",
    "Fix the typo 'recieve' in README.md.",
    "Add a --dry-run flag to the cleanup script that prints what it would delete.",
    "Write unit tests for the parse_duration helper, covering the edge cases you can find.",
    "Redesign the session store so it survives restarts without losing in-flight approvals.",
    "Find out why the integration suite deadlocks about one run in twenty on Windows only.",
]
STEER_MESSAGES = [
    "Actually use the staging config, not prod.",
    "Stop, that is the wrong file.",
    "After this, also update the changelog.",
    "When you are done, can you look at the flaky test too?",
]
RECALL_CASES = [
    (
        "Why is the staging deploy still failing with connection resets after the retry change?",
        [
            "Staging deploy failures were traced to TLS resets during the connect phase.",
            "To build the docs site run make docs from the repo root; output lands in site/.",
        ],
    ),
    (
        "Which port does the dashboard listen on again?",
        [
            "The owner prefers one commit per change and amends as changes accumulate.",
            "The dashboard runs on port 7778 and its health route is /api/health.",
        ],
    ),
    (
        "Write the commit message for this fix.",
        [
            "The owner prefers one commit per change and amends as changes accumulate.",
            "Full table scans are not allowed even in development because they throttle it.",
        ],
    ),
    (
        "Where do the built docs end up?",
        [
            "To build the docs site run make docs from the repo root; output lands in site/.",
            "Calendar times are in the owner's own time zone.",
        ],
    ),
]


def shop_page(after: bool = False) -> dict[str, Any]:
    nodes: list[dict[str, Any]] = []
    refs = iter(range(1, 10_000))

    def node(role: str, name: str, depth: int, ref: bool = True) -> None:
        row: dict[str, Any] = {"role": role, "name": name, "depth": depth}
        if ref:
            row["ref"] = f"e{next(refs)}"
        nodes.append(row)

    node("banner", "", 0, ref=False)
    for name in ("Home", "Deals", "Orders", f"Cart ({1 if after else 0})", "Sign in"):
        node("link", name, 1)
    node("searchbox", "Search the shop", 1)
    node("button", "Search", 1)
    node("heading", "Kettles", 0, ref=False)
    if after:
        node("status", "Added to cart: Red enamel kettle", 1, ref=False)
    node("combobox", "Sort by", 1)
    for color in ("Red", "Steel", "Black", "White", "Green", "Copper", "Blue", "Cream"):
        for kind in ("enamel kettle", "electric kettle"):
            title = f"{color} {kind}"
            node("heading", title, 1, ref=False)
            node("link", title, 2)
            node("text", f"{len(title) + 19}.99, in stock, ships tomorrow", 2, ref=False)
            node("button", "Add to cart", 2)
            node("button", "Save for later", 2)
    node("contentinfo", "", 0, ref=False)
    for name in ("Help", "Returns", "Privacy", "Terms", "Careers"):
        node("link", name, 1)
    return {"title": "Kettles | Example Shop", "nodes": nodes}


def form_page(after: bool = False) -> dict[str, Any]:
    email: dict[str, Any] = {"role": "textbox", "name": "Email address", "depth": 1, "ref": "e2"}
    if after:
        email["value"] = "sam@example.com"
    nodes: list[dict[str, Any]] = [
        {"role": "heading", "name": "Create your account", "depth": 0},
        {"role": "textbox", "name": "Full name", "depth": 1, "ref": "e1"},
        email,
        {"role": "textbox", "name": "Password", "depth": 1, "ref": "e3", "state": {"password": 1}},
        {"role": "checkbox", "name": "I agree to the terms", "depth": 1, "ref": "e4"},
        {"role": "button", "name": "Create account", "depth": 1, "ref": "e5"},
        {"role": "link", "name": "Already have an account? Sign in", "depth": 1, "ref": "e6"},
    ]
    return {"title": "Sign up | Example", "nodes": nodes}


PICKS = [
    (shop_page, "click", "add the red enamel kettle to the cart"),
    (shop_page, "click", "open the cart"),
    (shop_page, "click", "sort the kettles by price"),
    (form_page, "type", "the email address field"),
    (form_page, "click", "create the account"),
    (form_page, "click", "the terms checkbox"),
]
VERIFIES = [
    (shop_page, "click", {"ref": "e10"}, {"ok": True, "ref": "e10"}),
    (shop_page, "navigate", {"url": "https://shop.example/kettles"}, {"ok": True}),
    (form_page, "type", {"ref": "e2", "text": "sam@example.com"}, {"ok": True}),
    (form_page, "click", {"ref": "e5"}, {"ok": True, "ref": "e5"}),
]


def _capture(run: Callable[[], Any], page: Callable[[], dict[str, Any]]) -> Captured:
    seen: list[Captured] = []

    async def fake_page(_ctx: Any, method: str, *_args: Any, **_kwargs: Any) -> Any:
        assert method == "snapshot", method
        return page()

    async def fake_decide(_point: str, state: Any, questions: Any, **_kwargs: Any) -> None:
        seen.append((state, list(questions)))

    with (
        mock.patch.object(browser_decide._ops, "_page", fake_page),
        mock.patch("kiro_crew.decisions.gate.decide", fake_decide),
        mock.patch.object(skills_select.core, "decide", fake_decide),
    ):
        asyncio.run(run())
    assert len(seen) == 1, seen
    return seen[0]


def browser_requests() -> list[tuple[str, Captured]]:
    hooks = browser_decide.BrowserDecisions("measure")
    armed = browser_decide.Armed(text=True)
    out: list[tuple[str, Captured]] = []
    for page, op, target in PICKS:

        async def pick(op: str = op, target: str = target) -> None:
            snap = await browser_decide._snapshot(None)  # type: ignore[arg-type]
            assert snap is not None
            await hooks._pick(None, op, target, snap, armed)  # type: ignore[arg-type]

        out.append(("browser.step pick", _capture(pick, page)))
    for page, op, args, result in VERIFIES:
        before = browser_decide._ops.format_outline(page()["nodes"])

        async def verify(op: str = op, args: Any = args, result: Any = result) -> None:
            await hooks._verify(None, op, args, result, before, None)  # type: ignore[arg-type]

        out.append(("browser.step verify", _capture(verify, functools.partial(page, True))))
    return out


def skills_requests() -> list[tuple[str, Captured]]:
    batch = [{"key": k, "description": d} for k, d in SKILLS]
    out: list[tuple[str, Captured]] = []
    for text in MENU_MESSAGES:

        async def ask(text: str = text) -> None:
            await skills_select._ask_one(text, batch, [], session_key=None, extra={}, deadline=None)

        out.append(("skills.select", _capture(ask, dict)))
    return out


def requests_for(model: str) -> list[tuple[str, dict[str, Any]]]:
    rows: list[tuple[str, Captured]] = [
        ("model.route", (model_route.build_state(t), model_route.questions()))
        for t in ROUTE_MESSAGES
    ]
    rows += skills_requests()
    for text, snippets in RECALL_CASES:
        cands = [{"key": f"mem{i}", "snippet": s} for i, s in enumerate(snippets)]
        assert len(cands) == memory_recall.LOCAL_MAX_CANDIDATES, len(cands)
        state = memory_recall.build_state(text, cands)
        rows.append(("memory.recall", (state, memory_recall.build_questions(cands))))
    rows += [
        ("message.steer", (message_steer.build_state(t), message_steer.questions()))
        for t in STEER_MESSAGES
    ]
    rows += browser_requests()
    return [(point, _to_wire(state, model, qs)) for point, (state, qs) in rows]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _peak_gb(pid: int) -> float:
    for line in Path(f"/proc/{pid}/status").read_text(encoding="utf-8").splitlines():
        if line.startswith("VmHWM:"):
            return int(line.split()[1]) * 1024 / 1e9
    raise RuntimeError("no VmHWM")


def _send(url: str, body: dict[str, Any]) -> tuple[int, float]:
    data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={"content-type": "application/json"})
    t0 = time.perf_counter()
    try:
        # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected -- url is http://127.0.0.1, a port from _free_port() and SYSTEMONE_PATH, built in main()
        with _DIRECT.open(req, timeout=REQUEST_TIMEOUT_S) as resp:
            answer = json.loads(resp.read())
            status = int(resp.status) if isinstance(answer, dict) else -1
    except urllib.error.HTTPError as err:
        status = err.code
        err.close()
    except (OSError, ValueError):
        status = -1
    return status, time.perf_counter() - t0


def _p95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[math.ceil(len(ordered) * 0.95) - 1]


def _wait_up(server: subprocess.Popen[bytes], port: int, nonce: str) -> bool:
    deadline = time.monotonic() + HEALTH_WAIT_S
    while time.monotonic() < deadline and server.poll() is None:
        if local_runtime._health_ok(port, nonce):
            return True
        time.sleep(1)
    return False


def _measure(url: str, bodies: list[tuple[str, dict[str, Any]]], reps: int) -> dict[str, list]:
    for point, body in bodies:
        status, _secs = _send(url, body)
        if status != 200:
            raise RuntimeError(f"{point} answered {status}")
    times: dict[str, list[float]] = {}
    for _rep in range(reps):
        for point, body in bodies:
            status, secs = _send(url, body)
            if status != 200:
                raise RuntimeError(f"{point} answered {status}")
            times.setdefault(point, []).append(secs)
    return times


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    ap.add_argument("preset", choices=[m.id for m in local_models.LOCAL_MODELS])
    ap.add_argument("--python", required=True, help="the preset environment's python")
    ap.add_argument("--weights", required=True, help="the preset's weights directory")
    ap.add_argument("--reps", type=int, default=3, choices=range(1, 101), metavar="1-100")
    ap.add_argument("--servers", default=str(SERVERS), help="directory holding the launcher")
    ap.add_argument("--json", help="write every timing and the peak here")
    a = ap.parse_args()
    if not sys.platform.startswith("linux"):
        print("the peak memory is read from /proc, so this runs on Linux only", file=sys.stderr)
        return 2
    preset = local_models.get(a.preset)
    assert preset is not None
    bodies = requests_for(preset.model)
    port = _free_port()
    argv = [
        a.python,
        str(Path(a.servers) / preset.launcher),
        "--weights",
        a.weights,
        "--port",
        str(port),
    ]
    nonce = secrets.token_hex(16)
    fd, log_path = tempfile.mkstemp(prefix=f"measure-{preset.id}-", suffix=".server.log", dir=".")
    print(f"server log: {log_path}", file=sys.stderr)
    with os.fdopen(fd, "wb") as log:
        server = subprocess.Popen(  # noqa: S603
            # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args -- no shell; the interpreter, weights and launcher directory are the operator's own arguments to this local script, and the launcher name comes from the preset
            argv,
            stdin=subprocess.PIPE,
            stdout=log,
            stderr=subprocess.STDOUT,
            env={**os.environ, local_runtime.ATTEST_ENV: nonce},
        )
        try:
            if not _wait_up(server, port, nonce):
                print(f"the server did not come up; see {log_path}", file=sys.stderr)
                return 1
            times = _measure(
                f"http://127.0.0.1:{port}{local_models.SYSTEMONE_PATH}", bodies, a.reps
            )
            peak = _peak_gb(server.pid)
        finally:
            assert server.stdin is not None
            server.stdin.close()
            try:
                server.wait(timeout=30)
            except subprocess.TimeoutExpired:
                server.kill()
            server.wait()
    every = [s for values in times.values() for s in values]
    cpus = len(os.sched_getaffinity(0))
    print(f"{preset.id}: {cpus} CPUs available, {len(every)} timed requests")
    for point, values in [*times.items(), ("all", every)]:
        p50, p95 = statistics.median(values), _p95(values)
        print(f"  {point:20} n={len(values):3}  p50 {p50:6.3f} s  p95 {p95:6.3f} s")
    print(f"  peak resident memory {peak:.2f} GB")
    if a.json:
        Path(a.json).write_text(
            json.dumps({"preset": preset.id, "peak_gb": peak, "secs": times}), encoding="utf-8"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
