"""Probe step 2 for ``search_chat_history`` (throwaway branch, never merged).

Reuses ``bench.py``'s gateway, stand-in and rounds; writes its own timeline and keeps
every MCP server's stderr (one ``SCHPROBE {json}`` line per search call, see
``mcp_tools/sessions.py``). Two parts, one gateway per run:

``--part A`` (big recent chats): 1,000 old chats plus ``--big`` made-up chats of
``--big-mb`` MB whose mtime is held ahead of now (``sch_seed.py``), so the index never
takes them and every search folds them. ``--arm fix2`` writes ``<sessions>/.schprobe-fix2``
before the gateway starts, which turns on the fix 2 prototype in every MCP server (one
search log per process, memos kept). The run waits until the index is caught up on the
old chats, then times a warm round (every server's first call), ``--x1-calls`` single
calls and ``--x20-rounds`` rounds of 20 at once.

``--part B`` (index lag): ``--sessions`` old chats, no index. From the gateway's start
it samples the index every ``--sample-secs`` (rows whose stat matches the file, read
only) and makes one search every ``--search-secs``, until every chat in the search
window older than the quiet window has a fresh row, or ``--lag-limit`` passes. Then
the same after a restart (the index should be kept), and after a schema bump: the
index's ``user_version`` is set one below the code's before a second restart, which
makes ``_init_schema`` drop and rebuild it, as a version change does.

Output in ``--out-dir``: ``timeline-<name>.jsonl`` (phase starts and ends, seeding,
samples), ``server-logs-<name>/`` and ``gateway-<name>.log``.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import bench  # noqa: E402
from bench_agent import ALLOWED_ROOTS_ENV, check_command  # noqa: E402

QUIET_SECS = 120.0  # history_search._INDEX_QUIET_WINDOW_SECS
WINDOW = 2000  # config DEFAULT_SEARCH_SCAN_WINDOW: the index covers the newest 2,000


class Timeline:
    def __init__(self, path: Path) -> None:
        self._file = path.open("a", encoding="utf-8")
        self._lock = threading.Lock()

    def write(self, **row) -> None:
        row.setdefault("t", time.time())
        with self._lock:
            self._file.write(json.dumps(row) + "\n")
            self._file.flush()
        if row.get("event") != "sample":
            print(json.dumps(row), flush=True)


def index_state(sessions: Path) -> dict:
    """Fresh index rows against the transcripts on disk, read only."""
    now_ns = time.time_ns()
    stats = {}
    for path in sessions.glob("*.jsonl"):
        with contextlib.suppress(OSError):
            stats[path.stem] = path.stat()
    newest = sorted(stats, key=lambda k: stats[k].st_mtime_ns, reverse=True)[:WINDOW]
    quiet_cut = now_ns - int(QUIET_SECS * 1e9)
    target = {k for k in newest if stats[k].st_mtime_ns <= quiet_cut}
    db = sessions / ".index" / "session_index.db"
    rows, version, error = [], None, ""
    if db.is_file():
        try:
            uri = f"{db.resolve().as_uri()}?mode=ro"
            with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=5)) as conn:
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                rows = conn.execute(
                    "SELECT session_key, mtime_ns, size, dev, ino FROM session_entry"
                ).fetchall()
        except sqlite3.Error as exc:
            error = type(exc).__name__ + ": " + str(exc)[:80]
    fresh = set()
    for key, mtime_ns, size, dev, ino in rows:
        st = stats.get(key)
        if st and (st.st_mtime_ns, st.st_size, st.st_dev, st.st_ino) == (mtime_ns, size, dev, ino):
            fresh.add(key)
    return {
        "transcripts": len(stats),
        "target": len(target),
        "fresh_target": len(target & fresh),
        "fresh_total": len(fresh),
        "rows": len(rows),
        "user_version": version,
        "db_bytes": db.stat().st_size if db.is_file() else 0,
        "error": error,
    }


def wait_index(sessions: Path, timeline: Timeline, phase: str, limit: float, every: float,
               started: float, search=None, search_every: float = 0.0,
               version: int | None = None) -> float | None:
    """Sample until every target chat is fresh; returns seconds from *started*, or None.
    With *search*, calls it every *search_every* seconds between samples. With
    *version*, the index must also be back at that ``user_version`` (after a schema
    bump the old rows stay fresh until the new worker opens the index and drops them)."""
    deadline = time.monotonic() + limit
    next_search = time.monotonic()
    while time.monotonic() < deadline:
        state = index_state(sessions)
        elapsed = time.time() - started
        timeline.write(event="sample", phase=phase, since_start=round(elapsed, 2), **state)
        rebuilt = version is None or state.get("user_version") == version
        if rebuilt and state["target"] and state["fresh_target"] >= state["target"]:
            timeline.write(event="caught_up", phase=phase, since_start=round(elapsed, 2), **state)
            return elapsed
        if search is not None and time.monotonic() >= next_search:
            t0 = time.time()
            try:
                search()
                timeline.write(event="lag_search", phase=phase, t0=t0, secs=time.time() - t0)
            except Exception as exc:  # noqa: BLE001 - one failed call is its row
                timeline.write(event="lag_search_error", phase=phase, error=str(exc)[:300])
            next_search = time.monotonic() + search_every
            continue
        time.sleep(every)  # flake-ok: probe sampling, bounded by limit
    timeline.write(event="not_caught_up", phase=phase, limit=limit, **index_state(sessions))
    return None


def seeder(args, arm: str):
    """``before_spawn``: config and store as the bench does (no chats), then ours."""
    store_seed = bench._seed(args.store_copy, args.models, "on", args.member, args.store, (0, 0))

    def seed(env: dict[str, str], cwd: Path) -> None:
        store_seed(env, cwd)
        sessions = Path(env["KIROCREW_HOME"]) / "sessions"
        sessions.mkdir(parents=True, exist_ok=True)
        if arm == "fix2":
            (sessions / ".schprobe-fix2").write_text("1", encoding="utf-8")
        command = [sys.executable, str(HERE / "sch_seed.py"), "--store", args.store,
                   "--old", str(args.sessions)]
        if args.part == "A":
            command += ["--big", str(args.big), "--big-mb", str(args.big_mb)]
        done = subprocess.run(command, env=env, cwd=cwd, check=True, capture_output=True,
                              text=True, timeout=3600)  # flake-ok: probe seed child
        SEEDED.append(done.stdout.strip().splitlines()[-1])

    return seed


SEEDED: list[str] = []


def keep_logs(work: Path, out_dir: Path, name: str, home: Path | None) -> None:
    logs = out_dir / f"server-logs-{name}"
    logs.mkdir(parents=True, exist_ok=True)
    for log in work.glob("server-*.log"):
        shutil.copyfile(log, logs / log.name)
    if home is not None and (home / "gateway.log").is_file():
        shutil.copyfile(home / "gateway.log", out_dir / f"gateway-{name}.log")


#: How far ahead a grown big chat's mtime is set again, as sch_seed.py does, so the
#: index keeps deferring it (its size still changes, so its fold does not hold).
FUTURE_SECS = 4 * 3600


def grow_big(sessions: Path, count: int, timeline: Timeline) -> None:
    """Append one made-up message to each of the first *count* big chats, as a chat
    being written to gets one, through the product's own writer."""
    from kiro_crew.history import ConversationLog

    log = ConversationLog(sessions)
    stamp = time.time() + FUTURE_SECS
    grown = 0
    for number in range(count):
        key = f"chat-{80000 + number}-1796000000"
        log.append(key, "assistant", f"probe line {time.time_ns()} about the release plan")
        os.utime(log._path(key), (stamp, stamp))
        grown += 1
    timeline.write(event="grow", chats=grown)


def part_a(args, gateway, client, work, timeline, started) -> None:
    sessions = gateway.home / "sessions"
    slots = [bench._new_slot(client, index, args.member) for index in range(20)]
    wait_index(sessions, timeline, "index_before_timing", args.lag_limit, 3.0, started)
    tool = "search_chat_history"
    asked = 0
    plan = [("warm", 20, 1), ("x1", 1, args.x1_calls), ("x20", 20, args.x20_rounds)]
    for level_name, level, rounds in plan:
        t0 = time.time()
        for number in range(rounds):
            if args.append and level_name != "warm":
                grow_big(sessions, args.append, timeline)
            tag = f"{tool}-{level_name}-{number}"
            bench._round(client, slots, tool, "per-session", level, work, tag, asked)
            asked += level
        timeline.write(event="level", level=level_name, callers=level, rounds=rounds,
                       t0=t0, t1=time.time(), load1=os.getloadavg()[0])


def part_b(args, gateway, client, work, timeline, started) -> None:
    sessions = gateway.home / "sessions"
    slots = [bench._new_slot(client, 0, args.member)]
    asked = [0]

    def search_once(client=client, slots=slots) -> None:
        bench._round(client, slots, "search_chat_history", "per-session", 1, work,
                     f"lag-{asked[0]}", asked[0])
        asked[0] += 1

    wait_index(sessions, timeline, "start", args.lag_limit, args.sample_secs, started,
               search_once, args.search_secs)
    for phase in ("restart", "schema_bump"):
        if phase == "schema_bump":
            from kiro_crew.history_index import _INDEX_VERSION

            db = sessions / ".index" / "session_index.db"
            with contextlib.closing(sqlite3.connect(str(db), timeout=30)) as conn:
                conn.execute(f"PRAGMA user_version={_INDEX_VERSION - 1}")
                conn.commit()
            timeline.write(event="schema_bumped", to=_INDEX_VERSION - 1)
        restart_at = time.time()
        gateway = gateway.restart()
        timeline.write(event="restarted", phase=phase, secs=time.time() - restart_at)
        client = bench.Client(gateway.port, gateway.token)
        # A new chat, so its MCP server is a new process on the new gateway.
        new_slots = [bench._new_slot(client, 100 + len(phase), args.member)]

        def search_after(client=client, slots=new_slots) -> None:
            bench._round(client, slots, "search_chat_history", "per-session", 1, work,
                         f"lag-{asked[0]}", asked[0])
            asked[0] += 1

        # The count right after the restart, before any wait.
        timeline.write(event="after_restart", phase=phase, **index_state(sessions))
        wait_index(sessions, timeline, phase, args.lag_limit, args.sample_secs, restart_at,
                   search_after, args.search_secs,
                   _INDEX_VERSION if phase == "schema_bump" else None)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--part", choices=("A", "B"), required=True)
    parser.add_argument("--name", required=True, help="names this run's output files")
    parser.add_argument("--store-copy", type=Path, required=True)
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--member", required=True)
    parser.add_argument("--store", required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--sessions", type=int, default=1000)
    parser.add_argument("--arm", choices=("main", "fix2"), default="main")
    parser.add_argument("--big", type=int, default=20)
    parser.add_argument("--big-mb", type=float, default=1.0)
    parser.add_argument("--x1-calls", type=int, default=10)
    parser.add_argument("--x20-rounds", type=int, default=2)
    parser.add_argument(
        "--append", type=int, default=0, help="big chats that get one line before each round"
    )
    parser.add_argument("--sample-secs", type=float, default=3.0)
    parser.add_argument("--search-secs", type=float, default=5.0)
    parser.add_argument("--lag-limit", type=float, default=900.0)
    args = parser.parse_args()

    import kiro_crew
    from kiro_crew.agent import _resolve_kirocrew_bin
    from kiro_crew.testing.harness import spawn_feature_gateway

    checkout = HERE.parents[2]
    if checkout / "src" not in Path(kiro_crew.__file__).resolve().parents:
        raise SystemExit(f"kiro_crew comes from {kiro_crew.__file__}, not this checkout")
    scratch = os.environ.get("KIROCREW_SCRATCH", "")
    if not scratch:
        raise SystemExit("set KIROCREW_SCRATCH")
    for name in ("KIROCREW_SESSION_KEY", "KIROCREW_PORT"):
        os.environ.pop(name, None)  # flake-ok: the probe's own process
    os.environ[ALLOWED_ROOTS_ENV] = os.pathsep.join([str(checkout), scratch])
    check_command([sys.executable, _resolve_kirocrew_bin()])
    args.out_dir.mkdir(parents=True, exist_ok=True)
    timeline = Timeline(args.out_dir / f"timeline-{args.name}.jsonl")
    timeline.write(event="run", part=args.part, name=args.name, arm=args.arm,
                   sessions=args.sessions, big=args.big if args.part == "A" else 0,
                   big_mb=args.big_mb if args.part == "A" else 0, append=args.append,
                   cpus=os.cpu_count(),
                   load1=os.getloadavg()[0])
    if args.part == "B":
        args.arm = "main"
    with tempfile.TemporaryDirectory(prefix="sch-probe-", dir=scratch) as work_dir:
        work = Path(work_dir)
        stand_in = bench._launcher(work)
        check_command([str(stand_in)])
        home = None
        spawn_at = time.time()
        try:
            with spawn_feature_gateway(
                "minimal", "yolo", kiro_bin=stand_in, kas_backend=stand_in,
                before_spawn=seeder(args, args.arm), timeout=600,  # flake-ok: probe
            ) as gateway:
                started = time.time()
                home = gateway.home
                timeline.write(event="gateway_ready", spawn_secs=started - spawn_at,
                               seeded=SEEDED[-1] if SEEDED else "")
                client = bench.Client(gateway.port, gateway.token)
                (part_a if args.part == "A" else part_b)(
                    args, gateway, client, work, timeline, started
                )
                keep_logs(work, args.out_dir, args.name, home)
        except Exception as exc:  # noqa: BLE001 - the probe's failure is its row
            timeline.write(event="error", error=f"{type(exc).__name__}: {exc}"[:600])
            keep_logs(work, args.out_dir, args.name, None)
            return 1
    timeline.write(event="done", secs=time.time() - spawn_at)
    return 0


if __name__ == "__main__":
    sys.exit(main())
