"""Time Kiro Crew agent tools with 1, 5 and 20 callers at once, the way workers call them.

Opt-in, like the other scripts in ``test/perf``; the ``tool-concurrency.yml`` workflow
runs it nightly on a synthetic store built by ``make_store.py``. It starts an
isolated gateway from this checkout (``kiro_crew.testing.harness.spawn_feature_gateway``)
whose stand-in model is ``bench_agent.py``. Each caller is a real chat session; its
stand-in launches the session's own projected MCP server and calls the tool through it,
so a measured call takes the worker's whole path: the MCP server's dispatch, the
loopback request with the session's credentials, the gateway route and the store.

Two shapes, named in every row:

* ``per-session``: N sessions, one call each, started together. This is the default
  install, where each session runs its own MCP server.
* ``one-server``: one session sends N calls at once to its one server, the load a
  pooled backend sees when N sessions share it (from one session's credentials).

Every caller of a round signals ready and starts on one shared instant; each row
reports the latest start (``late_ms_max``). Every call of a search tool asks a
question no earlier call of that tool asked, warm-up included, as agents do, so a
cache that only answers repeats does not make a search look fast.
``local_knowledge_search`` rows count the searches that answered from keywords alone
(``keyword_only``), and ``learn_add`` rows count the saves left without a vector
(``no_vector``): both are what a full model queue costs besides time.

A ``knowledge.db`` beside ``--store-copy`` becomes the gateway's Knowledge Library.
``memory_recall`` rows also say which path answered: the gateway's recall children
alive before and after (``recall_children``), the CPU seconds they spent
(``recall_child_cpu_s``), and the recalls the gateway log says it answered for a
failed child (``recall_gateway_fallbacks``).

Not measured: ``memory_list`` answers only a Bot's own chat, and the bench's chats
are plain ones, so its rows time the refusal. ``work_brief`` is served only to a
session bound to a work item, which the bench's sessions are not.

Usage (every path a scratch path; ``KIROCREW_SCRATCH`` must be set):

    KIROCREW_HOME=<scratch>/unused KIRO_HOME=<scratch>/unused-kiro HOME=<scratch>/home \\
    TMPDIR=<scratch>/tmp .venv/bin/python test/perf/tool_concurrency/bench.py \\
        --store-copy <a member memory.db copy> --member <its member id> \\
        --store <its store name> --models <dir holding the embedding model> \\
        --out <scratch>/result.json [--tools memory_recall,learn_list] [--levels 1,5,20]

The gateway's own home is a fresh temporary directory under ``TMPDIR``; the bench's
own files live in a temporary directory under ``$KIROCREW_SCRATCH``, removed at exit. Every number
is printed with the host's 1-minute load average; a run on a busy host is not evidence.

Run it with this checkout's own ``.venv`` (``python -m venv .venv && .venv/bin/pip
install -e ".[dev]"``). The gateway writes its ``kirocrew`` launcher into each MCP
server's spec, and finds that launcher by walking up from the package to the first
``.venv``; a checkout nested inside another (a worktree under a clone) would otherwise
launch the outer install's servers. The script prints every program it launches and
refuses to start one from outside this checkout or ``$KIROCREW_SCRATCH``.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import http.cookiejar
import json
import os
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from bench_agent import ALLOWED_ROOTS_ENV, check_command  # noqa: E402
from index_wait import await_index_saved  # noqa: E402

#: Subjects of the questions a search tool asks. ``QUESTIONS`` pairs each with a
#: ``CONTEXTS`` entry, so a tool's calls ask different questions for 400 calls.
QUERIES = [
    "deploy pipeline review",
    "release candidate tag",
    "slack thread reply",
    "memory recall timeout",
    "worktree branch push",
    "sandbox home directory",
    "review bot finding",
    "embedding model download",
    "pod test gateway",
    "cron job schedule",
    "approval mode for tools",
    "knowledge library folder sync",
    "dashboard login page",
    "github issue triage",
    "code review comment reply",
    "agent spec mcp servers",
    "python test failure flaky",
    "disk space cleanup",
    "weekly report owners",
    "bedrock model access",
]

CONTEXTS = [
    "for a new member",
    "on windows",
    "after the upgrade",
    "in the slack channel",
    "for the nightly run",
    "on a shared machine",
    "with a large store",
    "when the gateway restarts",
    "for the release branch",
    "in the dashboard",
    "behind a proxy",
    "for a second bot",
    "after a failed sync",
    "on macos",
    "with no network",
    "for the on-call",
    "in a remote instance",
    "after a long idle",
    "for a fork pull request",
    "with many workers",
]

#: Every question, in the order a tool's calls ask them: 20 subjects, then the next
#: context. A run asks at most about 300 per tool, all different, more than the
#: gateway's 128-entry query-vector cache can hold back.
QUESTIONS = [f"{query} {context}" for context in CONTEXTS for query in QUERIES]

#: Each tool: the MCP server that serves it, its arguments, and the argument the
#: bench varies per call (a question from ``QUERIES``, or a unique text for a write).
TOOLS: dict[str, dict[str, Any]] = {
    # Reads.
    "memory_recall": {
        "server": "kirocrew-core",
        "arguments": {"query": "deploy pipeline review"},
        "vary_key": "query",
    },
    "learn_list": {"server": "kirocrew-core", "arguments": {"limit": 20}},
    "session_ledger_read": {"server": "kirocrew-core", "arguments": {}},
    "search_chat_history": {
        "server": "kirocrew-core",
        "arguments": {"query": "deploy pipeline review"},
        "vary_key": "query",
    },
    "get_chat_session": {
        "server": "kirocrew-core",
        "arguments": {"session_key": "chat-90001-1796000000", "max_messages": 20},
    },
    "list_sessions": {"server": "kirocrew-core", "arguments": {"limit": 20}},
    "local_knowledge_search": {
        "server": "kirocrew-core",
        "arguments": {"query": "deploy pipeline review"},
        "vary_key": "query",
    },
    "artifact_list": {"server": "kirocrew-core", "arguments": {}},
    "artifact_folder_list": {"server": "kirocrew-core", "arguments": {}},
    "cron_list": {"server": "kirocrew-cron", "arguments": {}},
    "memory_list": {"server": "kirocrew-mate", "arguments": {"kind": "directive", "limit": 20}},
    "nothing_to_do": {"server": "kirocrew-core", "arguments": {"note": "bench"}},
    # Writes.
    "learn_add": {
        "server": "kirocrew-core",
        "arguments": {"rule": "bench rule", "category": "knowledge"},
        "vary_key": "rule",
    },
    "session_ledger_record": {
        "server": "kirocrew-core",
        "arguments": {"event": "bench event"},
        "vary_key": "event",
    },
}


class Client:
    """Cookie-jar client for the bench gateway (see ``test_gateway_boot_matrix``)."""

    def __init__(self, port: int, token: str) -> None:
        self.port = port
        jar = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        with self._opener.open(
            f"http://localhost:{port}/api/status?token={token}", timeout=30
        ):  # flake-ok: bench script, a bound on a real request
            pass

    def call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(
            f"http://localhost:{self.port}{path}", data=data, method=method
        )
        request.add_header("Content-Type", "application/json")
        with self._opener.open(
            request, timeout=120
        ) as response:  # flake-ok: bench script, a bound on a real request
            raw = response.read()
        return json.loads(raw) if raw else {}


def _seed(
    store_copy: Path,
    models: Path,
    index_mode: str,
    member: str,
    store: str,
    history: tuple[int, int],
):
    """``before_spawn``: put the store copy, the model and the member into the home."""

    def seed(env: dict[str, str], cwd: Path) -> None:
        home = Path(env["KIROCREW_HOME"])
        target = home / "memory_stores" / store
        target.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(store_copy, target / "memory.db")
        # The member's notebook files, which every session of the member reads first.
        (target / "memory").mkdir(exist_ok=True)
        for name, heading in (
            ("preferences.md", "Member Preferences"),
            ("projects.md", "Member Projects"),
        ):
            (target / "memory" / name).write_text(f"# {heading}\n", encoding="utf-8")
        # The Knowledge Library make_store.py writes beside the store, when it is there.
        library = store_copy.with_name("knowledge.db")
        if library.is_file():
            (home / "workspace" / "knowledge").mkdir(parents=True, exist_ok=True)
            shutil.copyfile(library, home / "workspace" / "knowledge" / "knowledge.db")
        if models.is_dir() and not (home / "models").exists():
            shutil.copytree(models, home / "models")
        subprocess.run(
            [
                sys.executable,
                str(HERE / "seed_home.py"),
                member,
                store,
                index_mode,
                str(history[0]),
                str(history[1]),
            ],
            env=env,
            cwd=cwd,
            check=True,
            capture_output=True,
            timeout=1800,  # flake-ok: bench script, bounds the seed child
        )

    return seed


def _launcher(directory: Path) -> Path:
    """An executable ``kiro-cli`` stand-in that runs ``bench_agent.py`` under this Python."""
    path = directory / "bench-kiro-cli"
    path.write_text(
        f'#!/bin/sh\nexec "{sys.executable}" "{HERE / "bench_agent.py"}" "$@"\n', encoding="utf-8"
    )
    path.chmod(0o755)
    return path


def _new_slot(client: Client, index: int, member: str) -> str:
    slot = client.call("POST", "/api/chat/slots", {"title": f"bench {index}", "agent": member})
    return str(slot.get("key") or slot.get("slot") or "")


def _prompt(client: Client, slot: str, spec: Path) -> None:
    client.call("POST", "/api/chat?ws=1", {"message": f"[[TOOL_BENCH:{spec}]]", "slot": slot})


def _wait(paths: list[Path], limit: float) -> list[dict[str, Any]]:
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if all(path.exists() for path in paths):
            return [json.loads(path.read_text(encoding="utf-8")) for path in paths]
        time.sleep(0.2)  # flake-ok: polling a file another process writes, bounded
    missing = [str(path) for path in paths if not path.exists()]
    raise TimeoutError(f"no result after {limit:.0f} s: {missing}")


def _tagged(spec: dict[str, Any], tag: str) -> dict[str, Any]:
    """The tool's arguments; a write's text also names its round (``[<tag>]``), so the
    rows one level wrote can be found in the store afterwards."""
    arguments = dict(spec["arguments"])
    key = spec.get("vary_key")
    if key and key != "query":
        arguments[key] = f"{arguments[key]} [{tag}]"
    return arguments


def saved_without_vector(stores: Path, marker: str) -> int:
    """Lessons, in any store under *stores*, whose text holds *marker* and that have
    no vector yet: saves the model's full queue turned away. The gateway's repair
    sweep fills the live ones later.

    Retired rows count too: a session's next round shares most keywords with its last
    lesson, so each save retires the one before, and a retired row keeps its NULL."""
    total = 0
    for db in sorted(stores.glob("*/memory.db")):
        uri = f"{db.resolve().as_uri()}?mode=ro"
        with contextlib.closing(sqlite3.connect(uri, uri=True)) as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM semantic_memory WHERE embedding IS NULL"
                " AND key LIKE 'lesson.%' AND instr(value_json, ?) > 0",
                (marker,),
            ).fetchone()
        total += int(row[0])
    return total


def _live_without_vector(stores: Path, marker: str) -> int:
    """Live lessons holding *marker* that still have no vector (throwaway A/B)."""
    total = 0
    for db in sorted(stores.glob("*/memory.db")):
        uri = f"{db.resolve().as_uri()}?mode=ro"
        with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=30)) as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM semantic_memory WHERE embedding IS NULL AND is_deleted = 0"
                " AND key LIKE 'lesson.%' AND instr(value_json, ?) > 0",
                (marker,),
            ).fetchone()
        total += int(row[0])
    return total


def _fill_secs(stores: Path, marker: str, since: float, cap: float = 900.0):
    """Seconds from *since* until no live lesson holding *marker* lacks a vector."""
    while True:
        left = _live_without_vector(stores, marker)
        if left == 0:
            return round(time.time() - since, 1), 0
        if time.time() - since > cap:
            return None, left
        time.sleep(2)  # flake-ok: throwaway A/B polling the store, capped


def _stats(tool: str, label: str, level: int, rows: list[dict[str, Any]]) -> dict[str, Any]:
    ms = [row["ms"] for row in rows] or [0.0]
    return {
        "tool": tool,
        "label": label,
        "level": level,
        "calls": len(rows),
        "p50_ms": round(statistics.median(ms)),
        "p95_ms": round(_pct(ms, 0.95)),
        "max_ms": round(max(ms)),
        "failures": sum(not row["ok"] for row in rows),
        "reasons": sorted({row["reason"] for row in rows if row["reason"]})[:3],
        "load1": round(os.getloadavg()[0], 1),
    }


def _mix(client, slots, args, work: Path, report, gateway) -> None:
    """Throwaway A/B of learn_add answering before the embed (never merged).

    Slots 0-19 save, 20-39 recall. Rows: learn_add x1 and x20, one save's fill
    time, memory_recall x20 alone, memory_recall x20 while the 100 x20 saves get
    their vectors, the fill time of those 100 saves, and memory_recall x20 during
    20 savers (with the savers' own row).
    """
    import threading

    stores = gateway.home / "memory_stores"
    savers, recallers = slots[:20], slots[20:40]
    asked = [0]

    def emit(line: dict[str, Any]) -> None:
        report["rows"].append(line)
        print(json.dumps(line), flush=True)

    def rounds(tool: str, use, level: int, count: int, label: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for number in range(count):
            first = asked[0] if tool == "memory_recall" else 0
            tag = f"{label}-{number}"
            rows.extend(_round(client, use, tool, "per-session", level, work, tag, first))
            if tool == "memory_recall":
                asked[0] += level
        return rows

    rounds("learn_add", savers, 20, 1, "lawarm")
    rounds("memory_recall", recallers, 20, 1, "mrwarm")
    if args.index_mode == "on":
        await_index_saved(stores / args.store / "memory.db.index")
    emit(_stats("learn_add", "x1", 1, rounds("learn_add", savers, 1, 20, "la1")))
    rounds("learn_add", savers, 1, 1, "fillone")
    secs, left = _fill_secs(stores, "[fillone-", time.time())
    emit({"tool": "fill", "label": "x1", "secs": secs, "left": left})
    emit(_stats("memory_recall", "x20", 20, rounds("memory_recall", recallers, 20, 5, "mr20")))
    emit(_stats("learn_add", "x20", 20, rounds("learn_add", savers, 20, 5, "la20")))
    last_save = time.time()
    during: list[dict[str, Any]] = []
    left_at = []
    for number in range(5):
        left_now = _live_without_vector(stores, "[la20-")
        left_at.append(left_now)
        if number and left_now == 0:
            break
        during.extend(rounds("memory_recall", recallers, 20, 1, f"mrfill{number}"))
    line = _stats("memory_recall", "during-fill", 20, during)
    line["left_at_round_start"] = left_at
    emit(line)
    secs, left = _fill_secs(stores, "[la20-", last_save)
    emit({"tool": "fill", "label": "x20", "secs": secs, "left": left})
    stop = threading.Event()
    saved: list[dict[str, Any]] = []

    def save_loop() -> None:
        number = 0
        while not stop.is_set():
            tag = f"las-{number}"
            saved.extend(_round(client, savers, "learn_add", "per-session", 20, work, tag))
            number += 1

    saver = threading.Thread(target=save_loop, daemon=True)
    saver.start()
    time.sleep(1.0)  # flake-ok: throwaway A/B, let the savers start first
    recalls = rounds("memory_recall", recallers, 20, 5, "mrsave")
    stop.set()
    saver.join(timeout=600)
    emit(_stats("memory_recall", "during-saves", 20, recalls))
    emit(_stats("learn_add", "during-recall", 20, saved))


def _round(
    client, slots, tool, shape, level, work: Path, tag: str, first: int = 0
) -> list[dict[str, Any]]:
    """One round: *level* calls of *tool* at once, in *shape*. Returns the call rows.
    A search's calls ask ``QUESTIONS[first]`` onward, one each."""
    spec = TOOLS[tool]
    callers = slots[:level] if shape == "per-session" else slots[:1]
    calls = 1 if shape == "per-session" else level
    outs = []
    for index, slot in enumerate(callers):
        out = work / f"{tag}-{index}.json"
        path = work / f"{tag}-{index}.spec.json"
        path.write_text(
            json.dumps(
                {
                    "server": spec["server"],
                    "tool": tool,
                    "arguments": _tagged(spec, tag),
                    "vary_key": spec.get("vary_key", ""),
                    "queries": QUESTIONS if spec.get("vary_key") == "query" else [],
                    "first": first,
                    "caller": index,
                    "calls": calls,
                    "wait_secs": float(os.environ.get("BENCH_WAIT", "300")),
                    "out": str(out),
                }
            ),
            encoding="utf-8",
        )
        outs.append((slot, path, out))
    limit = float(os.environ.get("BENCH_WAIT", "300"))
    with concurrent.futures.ThreadPoolExecutor(len(outs)) as pool:
        sends = [pool.submit(_prompt, client, slot, path) for slot, path, _ in outs]
        # Start every caller on one instant, once each has its server in hand.
        ready = [out.with_suffix(".ready") for _, _, out in outs]
        deadline = time.monotonic() + limit
        while not all(path.exists() for path in ready):
            # A caller that failed (it writes its out file) or never got ready ends
            # the round: releasing the others would time a smaller crowd as this one.
            broken = [str(out) for _, _, out in outs if out.exists()]
            if (
                broken
                or time.monotonic() > deadline
                or any(send.done() and send.exception() for send in sends)
            ):
                go = work / f"{tag}.go"
                go.write_text(str(time.time()), encoding="utf-8")  # release, then fail
                # The failed caller's own error, so the row says why it broke.
                detail = Path(broken[0]).read_text(encoding="utf-8")[:1000] if broken else ""
                raise RuntimeError(f"round {tag} did not start together: {broken[:2]} {detail}")
            time.sleep(0.01)  # flake-ok: polling files the stand-ins write, bounded
        go_temp = work / f"{tag}.go.tmp"
        go_temp.write_text(str(time.time() + 0.2), encoding="utf-8")
        os.replace(go_temp, work / f"{tag}.go")
        for send in sends:
            send.result()
    try:
        results = _wait([out for _, _, out in outs], limit)
    except TimeoutError:
        detail = client.call("GET", f"/api/chat/slots/{callers[0]}")
        print(json.dumps(detail)[-3000:], file=sys.stderr)
        raise
    errors = [result["error"] for result in results if result.get("error")]
    if errors:
        raise RuntimeError(errors[0][:300])
    for command in sorted({json.dumps(result.get("command", [])) for result in results}):
        # Each stand-in checked its server before launching it; checked again here
        # so the run's printed record names every server program it used.
        check_command(json.loads(command))
        if command not in _SEEN_COMMANDS:
            _SEEN_COMMANDS.add(command)
            print(json.dumps({"mcp_server_command": json.loads(command)}), flush=True)
    return [row for result in results for row in result["rows"]]


_SEEN_COMMANDS: set[str] = set()


#: The gateway's log lines for a memory recall that a recall child did not answer.
_GATEWAY_ANSWERED = ("answering in the gateway", "recalls run in the gateway")


def _recall_children(gateway_pid: int) -> tuple[int, float]:
    """The gateway's live recall children and the CPU seconds they have used (Linux).

    shortcut: CPU time, not a count per call; a child that exits within a round
    takes its seconds with it. Upgrade to a per-call count if the product logs one.
    """
    tick, count, cpu = os.sysconf("SC_CLK_TCK"), 0, 0.0
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            if b"kiro_crew.recall_pool" not in (proc / "cmdline").read_bytes().split(b"\0"):
                continue
            fields = (proc / "stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()
            parent = int(fields[1])
            while parent > 1 and parent != gateway_pid:
                stat = Path(f"/proc/{parent}/stat").read_text(encoding="utf-8")
                parent = int(stat.rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        if parent == gateway_pid:
            count += 1
            cpu += (int(fields[11]) + int(fields[12])) / tick
    return count, cpu


def _gateway_answered(log: Path) -> int:
    """How many recalls the gateway log says a child failed to answer, so far."""
    try:
        text = log.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return 0
    return sum(text.count(words) for words in _GATEWAY_ANSWERED)


def _pct(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round(q * (len(ordered) - 1))))] if ordered else 0.0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--store-copy", type=Path, required=True)
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--tools", default=",".join(TOOLS))
    parser.add_argument("--levels", default="1,5,20")
    parser.add_argument("--shapes", default="per-session,one-server")
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--index-mode", default="off")
    parser.add_argument("--history-sessions", type=int, default=1000)
    parser.add_argument("--history-messages", type=int, default=40)
    parser.add_argument("--list", action="store_true", help="print each server's tools and stop")
    parser.add_argument("--mix", action="store_true", help="throwaway learn_add A/B rows")
    parser.add_argument("--member", required=True, help="the member id the store copy belongs to")
    parser.add_argument("--store", required=True, help="the store name the copy was taken from")
    args = parser.parse_args()

    import kiro_crew
    from kiro_crew.agent import _resolve_kirocrew_bin
    from kiro_crew.testing.harness import spawn_feature_gateway

    checkout = HERE.parents[2]
    if checkout / "src" not in Path(kiro_crew.__file__).resolve().parents:
        raise SystemExit(f"kiro_crew comes from {kiro_crew.__file__}, not this checkout")
    if not args.store or Path(args.store).name != args.store or args.store in (".", ".."):
        raise SystemExit("--store is a store name, not a path")
    scratch = os.environ.get("KIROCREW_SCRATCH", "")
    if not scratch:
        raise SystemExit("set KIROCREW_SCRATCH: the bench keeps its files there")
    # A bench started from inside a Kiro Crew chat inherits that chat's session key,
    # and every MCP server the gateway launches would then claim to act for it.
    for name in ("KIROCREW_SESSION_KEY", "KIROCREW_PORT"):
        os.environ.pop(name, None)  # flake-ok: the bench's own process, before any child

    # Every program a run launches must come from this checkout or the scratch
    # directory: the gateway writes its own launcher into each MCP server's spec,
    # and that launcher is found by walking up from the package to a ``.venv``.
    roots = [str(checkout), scratch]
    os.environ[ALLOWED_ROOTS_ENV] = os.pathsep.join(roots)  # flake-ok: stand-ins inherit it
    launcher = _resolve_kirocrew_bin()
    print(json.dumps({"allowed_roots": roots, "python": sys.executable, "kirocrew": launcher}))
    check_command([sys.executable, launcher])

    with tempfile.TemporaryDirectory(prefix="tool-bench-", dir=scratch) as work_dir:
        work = Path(work_dir)
        try:
            return _run(args, work, spawn_feature_gateway)
        finally:
            # The MCP servers' stderr logs go beside --out when anything failed.
            if any("harness_error" in row or row.get("failures") for row in _REPORT_ROWS):
                logs = args.out.with_suffix(".server-logs")
                logs.mkdir(exist_ok=True)
                for log in work.glob("server-*.log"):
                    shutil.copyfile(log, logs / log.name)


_REPORT_ROWS: list[dict[str, Any]] = []


def _run(args, work: Path, spawn_feature_gateway) -> int:
    stand_in = _launcher(work)
    check_command([str(stand_in)])
    levels = [int(level) for level in args.levels.split(",")]
    report: dict[str, Any] = {
        "rows": _REPORT_ROWS,
        "index_mode": args.index_mode,
        "cpus": os.cpu_count(),
        "load_at_start": [round(value, 1) for value in os.getloadavg()],
    }
    with spawn_feature_gateway(
        "minimal",
        "yolo",
        kiro_bin=stand_in,
        # Every chat runs on the KAS engine: the harness's fake engine
        # starts the stand-in; kiro_bin alone is never launched.
        kas_backend=stand_in,
        before_spawn=_seed(
            args.store_copy,
            args.models,
            args.index_mode,
            args.member,
            args.store,
            (args.history_sessions, args.history_messages),
        ),
        timeout=180,  # flake-ok: bench script, gateway start budget
    ) as gateway:
        client = Client(gateway.port, gateway.token)
        count = 40 if args.mix else max(levels)
        slots = [_new_slot(client, index, args.member) for index in range(count)]
        if args.mix:
            try:
                _mix(client, slots, args, work, report, gateway)
            except Exception as exc:  # noqa: BLE001 - the row says why
                line = {"tool": "mix", "harness_error": f"{type(exc).__name__}: {exc}"[:300]}
                report["rows"].append(line)
                print(json.dumps(line), flush=True)
            args.out.write_text(json.dumps(report, indent=1), encoding="utf-8")
            return 0
        if args.list:
            spec, out = work / "list.spec.json", work / "list.json"
            spec.write_text(json.dumps({"list": True, "out": str(out)}), encoding="utf-8")
            _prompt(client, slots[0], spec)
            listing = _wait([out], 180.0)[0]
            args.out.write_text(json.dumps(listing, indent=1), encoding="utf-8")
            print(json.dumps(listing))
            return 0
        for tool in args.tools.split(","):
            try:
                _measure(client, slots, tool, args, levels, work, report, gateway)
            except Exception as exc:  # noqa: BLE001 - one tool's failure is its row
                line = {"tool": tool, "harness_error": f"{type(exc).__name__}: {exc}"[:300]}
                report["rows"].append(line)
                print(json.dumps(line), flush=True)
    args.out.write_text(json.dumps(report, indent=1), encoding="utf-8")
    return 0


def _measure(client, slots, tool, args, levels, work, report, gateway) -> None:
    """Warm *tool* once, then time it at each shape and level; one row each."""
    # Warm every session's server and the store once, unmeasured.
    _round(client, slots, tool, "per-session", max(levels), work, f"{tool}-warm")
    asked = max(levels)  # questions this tool's calls have asked so far
    if tool == "memory_recall" and args.index_mode == "on":
        # Time no recall while the gateway still builds its index: the single calls
        # would be the gateway's own answers, not the recall children's.
        await_index_saved(gateway.home / "memory_stores" / args.store / "memory.db.index")
    shapes = args.shapes.split(",")
    for shape in shapes:
        for level in levels:
            # One caller is the same call in either shape: measure it once, under
            # per-session when that shape runs too.
            if shape == "one-server" and level == 1 and "per-session" in shapes:
                continue
            rows: list[dict[str, Any]] = []
            children_before = _recall_children(gateway.proc.pid)
            fallbacks_before = _gateway_answered(gateway.home / "gateway.log")
            # At least 20 single calls, so the single-call p95 the ratios divide by
            # is not the maximum of a handful.
            rounds = max(args.rounds, -(-20 // level)) if level == 1 else args.rounds
            for number in range(rounds):
                tag = f"{tool}-{shape}-{level}-{number}"
                rows.extend(_round(client, slots, tool, shape, level, work, tag, asked))
                asked += level
            ms = [row["ms"] for row in rows]
            line = {
                "tool": tool,
                "shape": "per-session" if level == 1 else shape,
                "level": level,
                "calls": len(rows),
                "p50_ms": round(statistics.median(ms)),
                "p95_ms": round(_pct(ms, 0.95)),
                "max_ms": round(max(ms)),
                "failures": sum(not row["ok"] for row in rows),
                "reasons": sorted({row["reason"] for row in rows if row["reason"]})[:3],
                "late_ms_max": round(max(row.get("late_ms", 0.0) for row in rows)),
                "load1": round(os.getloadavg()[0], 1),
            }
            if tool == "local_knowledge_search":
                # Only this tool says when it answered from keywords alone.
                line["keyword_only"] = sum(bool(row.get("keyword_only")) for row in rows)
            if tool == "learn_add":
                # Counted right after the level's last round; the repair sweep may
                # already have filled a few.
                line["no_vector"] = saved_without_vector(
                    gateway.home / "memory_stores", f"[{tool}-{shape}-{level}-"
                )
            if tool == "memory_recall":
                # Which path answered: CPU the recall children spent in these rounds,
                # and the recalls the gateway log says it answered for a failed child.
                children, cpu = _recall_children(gateway.proc.pid)
                line["recall_children"] = [children_before[0], children]
                line["recall_child_cpu_s"] = round(cpu - children_before[1], 2)
                line["recall_gateway_fallbacks"] = (
                    _gateway_answered(gateway.home / "gateway.log") - fallbacks_before
                )
            report["rows"].append(line)
            print(json.dumps(line), flush=True)


if __name__ == "__main__":
    sys.exit(main())
