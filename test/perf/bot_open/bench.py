"""Time opening a Bot's chat and its Dashboard tab on a gateway as big as a busy install.

Opt-in, like the other scripts in ``test/perf``: nothing runs it in CI, and it does
nothing unless ``KIROCREW_PERF_BOT_OPEN=1`` is set. It starts an isolated gateway from
this checkout (``kiro_crew.testing.harness.spawn_feature_gateway``), seeds it with
``seed_home.py``, opens every Bot's thread once, restarts the gateway, grows each
Bot's chat file to the size given in ``--bot-mb``, restarts it again so it reads them
from disk, and then times the requests the dashboard sends when a person opens a Bot:

* ``POST /api/members/{slug}/thread``          the Bot's chat slot;
* ``GET /api/chat/slots/{slot}``               the newest page of its chat;
* ``GET /api/members/{slug}/dashboard``        its Dashboard tab;
* ``GET /api/skills``                          the composer's skill list, for that chat;
* ``GET /v1/crew/owner/bots`` and ``GET /api/agents/catalog``, the Bots list and the picker.

Two scenarios, each repeated ``--rounds`` times:

* ``one-at-a-time``: open each Bot once the previous one's thread, chat page and
  Dashboard tab have answered;
* ``switching``:     open every Bot, one each ``--gap-ms``, without waiting, the way a
  person clicks down the Bots list.

"Open" is the later of the chat page and the Dashboard tab, the two things the
person waits for. Each open sends its six requests at once, as a re-open does with
cold caches: once the page holds the Bot's chat key, nothing waits for the thread.
On a Bot's first open the dashboard sends the chat page, the skill list and the
agent catalog only after the thread answers, so a first open also waits for the
thread; this bench leaves that wait out on both trees. The other requests load
beside them and the next open does not wait for them, as in the dashboard. The
reads go through a copy of the dashboard's read gate (:class:`ReadGate`), so a slow
read holds its place and the reads behind it wait, and each time counts from the
queueing. A read whose deadline expires in the line leaves without being sent. A
read asked for while the same read is out (the Bots list) joins it, as the
dashboard's query cache does. The agent catalog read never joins one: the dashboard
shares it only within one task (``website/src/hooks/useAgents.ts``), so each open
sends its own. ``--busy-threads N`` starts N pure-Python threads inside the gateway
(through a ``sitecustomize`` on its ``PYTHONPATH``), so its GIL is as busy as on a
gateway running many agent turns at once. Where the platform provides it, the report
includes the host's 1-minute load average; a run on a busy host is not evidence.

To time another tree (main, for a before and after), put its ``src`` first on
``PYTHONPATH``: the harness starts the gateway from the ``kiro_crew`` it imports.

Usage (the output is a scratch path; the script creates and removes its user home):

    KIROCREW_PERF_BOT_OPEN=1 .venv/bin/python test/perf/bot_open/bench.py \\
        --out <scratch>/result.json
"""

from __future__ import annotations

import argparse
import collections
import concurrent.futures
import http.cookiejar
import json
import os
import random
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent

#: Bot chat file sizes in MB, largest first, as measured on the reporting install.
BOT_MB = "101,55.6,55.2,45.5,44,25.4,25.4,21.8,20.4,20.1,7.1,6.8,5.7,5.1,4,3.6,3.6,1.1,0.2,0.1,0"

COUNTS = {
    "crew_skills": 164,
    "user_skills": 15,
    "linked_skills": 193,
    "agents": 23,
    "small_sessions": 2000,
}

# Matches SKILLS_TIMEOUT_MS in website/src/api/client/skills.ts.
SKILLS_TIMEOUT_MS = 15_000


class ReadGate:
    """The dashboard's read gate (``website/src/api/readGate.ts``) for one tab.

    At most ``WIDTH`` reads are out at once. A read a person waits on (a front read)
    goes first and may use one place more. A queued read whose deadline expires leaves
    without being sent. An admitted read keeps its place until it answers or times out.
    """

    WIDTH = 4
    FRONT_WIDTH = WIDTH + 1

    def __init__(self) -> None:
        self._turns = threading.Condition()
        self._out = 0
        self._lines: dict[bool, collections.deque] = {
            True: collections.deque(),
            False: collections.deque(),
        }

    def _may_go(self, ticket: object, front: bool) -> bool:
        if self._lines[front][0] is not ticket:
            return False
        if front:
            return self._out < self.FRONT_WIDTH
        return not self._lines[True] and self._out < self.WIDTH

    def enter(self, front: bool, deadline: float | None = None) -> bool:
        ticket = object()
        line = self._lines[front]
        with self._turns:
            line.append(ticket)
            while True:
                remaining = None if deadline is None else deadline - time.perf_counter()
                if remaining is not None and remaining <= 0:
                    line.remove(ticket)
                    self._turns.notify_all()
                    return False
                if self._may_go(ticket, front):
                    line.popleft()
                    self._out += 1
                    self._turns.notify_all()
                    return True
                wait_for = 1 if remaining is None else remaining
                self._turns.wait(timeout=wait_for)  # flake-ok: bench script, bounded turn wait

    def leave(self) -> None:
        with self._turns:
            self._out -= 1
            self._turns.notify_all()


class Client:
    """Cookie-jar client for the bench gateway, safe to share between threads.

    Reads wait at *gate* when one is given, as the dashboard's do, so a slow read
    delays the ones queued behind it. Writes never wait there. A request's time runs
    from its queueing to its answer.
    """

    def __init__(self, port: int, token: str, gate: ReadGate | None = None) -> None:
        self._gate = gate
        self._in_flight: dict[tuple[object, ...], concurrent.futures.Future] = {}
        self._in_flight_lock = threading.Lock()
        self._uncapped: list[tuple[str, str, float, concurrent.futures.Future]] = []
        self.base = f"http://localhost:{port}"
        jar = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        with self._opener.open(
            f"{self.base}/api/status?token={token}", timeout=60
        ):  # flake-ok: bench script, a bound on a real request
            pass

    def call(
        self,
        method: str,
        path: str,
        *,
        body: Any = None,
        session: str = "",
        front: bool = False,
        deadline_ms: int = 0,
        uncapped_route: str = "",
        bot: str = "",
        share: bool = True,
    ) -> tuple[int, float, Any]:
        """``(status, milliseconds, parsed body or None)`` of one request.

        A read asked for while the same read is out joins it, as the dashboard's
        query cache does, unless *share* is false, and its time runs from its own asking.
        """
        if method != "GET":
            return self._send(method, path, body=body, session=session, front=front)
        start = time.perf_counter()
        # A read that does not share gets a key no other read has.
        key = (path, session, deadline_ms) if share else (path, session, deadline_ms, object())
        with self._in_flight_lock:
            shared = self._in_flight.get(key)
            if shared is None:
                shared = self._in_flight[key] = concurrent.futures.Future()
                leader = True
            else:
                leader = False
        if leader:
            try:
                if deadline_ms:
                    result = self._send_with_deadline(
                        method,
                        path,
                        session=session,
                        front=front,
                        deadline_ms=deadline_ms,
                        uncapped_route=uncapped_route,
                        bot=bot,
                    )
                else:
                    result = self._send(method, path, session=session, front=front)
                shared.set_result(result)
            except BaseException as exc:
                shared.set_exception(exc)
            finally:
                with self._in_flight_lock:
                    self._in_flight.pop(key, None)
        status, _, parsed = shared.result()
        return status, (time.perf_counter() - start) * 1000, parsed

    def _start_send(self, method: str, path: str, *, session: str) -> concurrent.futures.Future:
        future: concurrent.futures.Future = concurrent.futures.Future()

        def run() -> None:
            try:
                future.set_result(self._send(method, path, session=session, gated=False))
            except BaseException as exc:
                future.set_exception(exc)

        threading.Thread(target=run, name="bench-http", daemon=True).start()
        return future

    def _send_with_deadline(
        self,
        method: str,
        path: str,
        *,
        session: str,
        front: bool,
        deadline_ms: int,
        uncapped_route: str,
        bot: str,
    ) -> tuple[int, float, Any]:
        started = time.perf_counter()
        deadline = started + deadline_ms / 1000
        gate = self._gate
        entered = False
        try:
            if gate is not None:
                entered = gate.enter(front, deadline)
                if not entered:
                    return 0, (time.perf_counter() - started) * 1000, None
            sent = time.perf_counter()
            future = self._start_send(method, path, session=session)
            if uncapped_route:
                with self._in_flight_lock:
                    self._uncapped.append((uncapped_route, bot, sent, future))
            try:
                return future.result(
                    timeout=max(0.0, deadline - time.perf_counter())
                )  # flake-ok: bench script, uses the dashboard's remaining deadline
            except concurrent.futures.TimeoutError:
                if future.done():
                    return future.result()
                return 0, (time.perf_counter() - started) * 1000, None
        finally:
            if gate is not None and entered:
                gate.leave()

    def drain_uncapped(self) -> list[dict]:
        with self._in_flight_lock:
            pending, self._uncapped = self._uncapped, []
        rows = []
        for route, bot, sent, future in pending:
            try:
                status, ms, _ = future.result()
                row = {"route": route, "ms": ms, "status": status, "bot": bot}
            except BaseException as exc:
                row = {
                    "route": route,
                    "ms": (time.perf_counter() - sent) * 1000,
                    "status": 0,
                    "bot": bot,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            rows.append(row)
        return rows

    def _send(
        self,
        method: str,
        path: str,
        *,
        body: Any = None,
        session: str = "",
        front: bool = False,
        gated: bool = True,
    ) -> tuple[int, float, Any]:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.base + path, data=data, method=method)
        request.add_header("Content-Type", "application/json")
        request.add_header("Origin", self.base)
        if session:
            request.add_header("X-Session-Key", session)
        gate = self._gate if gated and method == "GET" else None
        start = time.perf_counter()
        entered = False
        try:
            if gate is not None:
                entered = gate.enter(front)
            with self._opener.open(
                request, timeout=600
            ) as response:  # flake-ok: bench script, a bound on a real request
                raw = response.read()
                status = response.status
        except urllib.error.HTTPError as exc:
            raw, status = exc.read(), exc.code
        finally:
            if gate is not None and entered:
                gate.leave()
        elapsed = (time.perf_counter() - start) * 1000
        try:
            parsed = json.loads(raw) if raw else None
        except ValueError:
            parsed = None
        return status, elapsed, parsed


#: Started in the gateway process only, by ``--busy-threads``: pure-Python work that
#: keeps the GIL as busy as a gateway running many agent turns at once, while the
#: flag file exists (only during the timed scenarios, so the setup stays quick).
_BUSY_SITECUSTOMIZE = """\
import os
import sys
import threading
import time

def _spin():
    while True:
        if not os.path.exists({flag!r}):
            time.sleep(0.2)
            continue
        for _ in range(20):
            sum(len(str(i)) for i in range(5000))

_argv = getattr(sys, "orig_argv", [])
if "kiro_crew" in _argv and "gateway" in _argv:
    for _ in range({threads}):
        threading.Thread(target=_spin, name="bench-busy", daemon=True).start()
"""


def busy_gateway(threads: int, directory: Path) -> Path:
    """Give the gateway this process starts *threads* GIL-busy threads; return their flag."""
    directory.mkdir(parents=True, exist_ok=True)
    flag = directory / "busy-on"
    source = _BUSY_SITECUSTOMIZE.format(threads=threads, flag=str(flag))
    (directory / "sitecustomize.py").write_text(source)
    os.environ["PYTHONPATH"] = os.pathsep.join(
        p for p in (str(directory), os.environ.get("PYTHONPATH", "")) if p
    )  # flake-ok: bench script, the gateway it starts inherits this path
    return flag


def _seed(plan: dict, out: dict):
    """``before_spawn``: run ``seed_home.py`` in the gateway's environment."""

    def seed(env: dict[str, str], cwd: Path) -> None:
        done = subprocess.run(
            [sys.executable, str(HERE / "seed_home.py"), json.dumps(plan)],
            env=env,
            cwd=cwd,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=1800,  # flake-ok: bench script, bounds the seed child
        )
        out.update(json.loads(done.stdout.strip().splitlines()[-1]))

    return seed


def grow_chat(path: Path, target_bytes: int, seed: int) -> int:
    """Append rows shaped like a Bot's chat (mostly tool rows) until *path* holds *target_bytes*."""
    rng = random.Random(seed)
    words = ["".join(rng.choices("abcdefghijklmnop", k=rng.randint(3, 9))) for _ in range(3000)]

    def text(n: int) -> str:
        return " ".join(rng.choice(words) for _ in range(max(1, n // 7)))[:n]

    added = 0
    size = path.stat().st_size if path.exists() else 0
    with path.open("a", encoding="utf-8") as fh:
        while size < target_bytes:
            n = added
            ts = f"2026-12-{1 + n % 28:02d}T{n % 24:02d}:{n % 60:02d}:00.000000+00:00"
            pick = rng.random()
            if pick < 0.89:
                row = {
                    "role": "tool",
                    "content": text(47),
                    "ts": ts,
                    "source_thread": "",
                    "source_user": "",
                    "meta": {
                        "tool_call_id": f"tooluse_{n:020d}",
                        "purpose": "",
                        "input": text(rng.choice([52, 200, 900])),
                        "kind": "execute",
                        "mid": f"g{seed}m{n}",
                        "done": True,
                        "output": text(rng.choice([300, 1500, 3300, 12000])),
                    },
                }
            elif pick < 0.93:
                row = {
                    "role": "assistant",
                    "content": text(rng.choice([200, 2000, 9000])),
                    "ts": ts,
                }
                row.update(
                    {"source_thread": "", "source_user": "", "meta": {"mid": f"g{seed}m{n}"}}
                )
            elif pick < 0.97:
                row = {
                    "role": "nudge",
                    "content": text(59),
                    "ts": ts,
                    "source_thread": "",
                    "source_user": "",
                }
                row["meta"] = {"nudge": {"cycle": n, "loop_id": "benchloop"}, "mid": f"g{seed}m{n}"}
            else:
                row = {"role": "user", "content": text(rng.choice([80, 1200])), "ts": ts}
                row.update(
                    {"source_thread": "", "source_user": "", "meta": {"mid": f"g{seed}m{n}"}}
                )
            line = json.dumps(row) + "\n"
            fh.write(line)
            size += len(line.encode("utf-8"))
            added += 1
    return added


def _successful(status: int) -> bool:
    return 200 <= status < 400


def open_bot(
    client: Client,
    bot: dict,
    record: list,
    lock: threading.Lock,
    pool: concurrent.futures.ThreadPoolExecutor,
) -> list[concurrent.futures.Future]:
    """Send one Bot open's requests at once; return when the person sees the Bot.

    Every route's time is recorded as it answers; the futures are returned so the
    scenario can wait for the background ones before it summarizes.
    """
    slug, member, slot, agent = bot["slug"], bot["member"], bot["slot"], bot["agent"]
    session = f"dashboard:{slot}"
    quoted = urllib.parse.quote(slot, safe="")
    page = "?limit=60&cursor=1&page_bytes=1&prompt_above=1"
    # (method, path, session, front, deadline): the chat page, the Bot's Dashboard
    # tab and the skill list are front reads; the Bots list and agent catalog are
    # ordinary re-reads. The skill deadline matches api/client/skills.ts.
    asks = {
        "thread": ("POST", f"/api/members/{slug}/thread", "", False, 0),
        "chat_page": ("GET", f"/api/chat/slots/{quoted}{page}", "", True, 0),
        "dashboard": (
            "GET",
            f"/api/members/{slug}/dashboard?member={urllib.parse.quote(member, safe='')}",
            "",
            True,
            0,
        ),
        "skills": (
            "GET",
            f"/api/skills?agent={urllib.parse.quote(agent, safe='')}",
            session,
            True,
            SKILLS_TIMEOUT_MS,
        ),
        "owner_bots": ("GET", "/v1/crew/owner/bots", "", False, 0),
        "agents_catalog": ("GET", "/api/agents/catalog", slot, False, 0),
    }

    def ask(name: str, method: str, path: str, sess: str, front: bool, deadline_ms: int) -> dict:
        start = time.perf_counter()
        try:
            status, ms, _ = client.call(
                method,
                path,
                session=sess,
                front=front,
                deadline_ms=deadline_ms,
                uncapped_route=f"{name}_uncapped",
                bot=slug,
                share=name != "agents_catalog",
            )
            row = {"route": name, "ms": ms, "status": status, "bot": slug}
        except BaseException as exc:
            row = {
                "route": name,
                "ms": (time.perf_counter() - start) * 1000,
                "status": 0,
                "bot": slug,
                "error": f"{type(exc).__name__}: {exc}",
            }
        with lock:
            record.append(row)
        return row

    futures = {name: pool.submit(ask, name, *request) for name, request in asks.items()}
    # The person waits for the thread, chat and Dashboard tab; the skill list, Bots
    # list and agent catalog load beside them, and the next click does not wait.
    foreground = ("thread", "chat_page", "dashboard")
    concurrent.futures.wait([futures[name] for name in foreground])
    rows = {name: futures[name].result() for name in foreground}
    opened = max(rows[name]["ms"] for name in ("chat_page", "dashboard"))
    failed = [name for name in foreground if not _successful(rows[name]["status"])]
    with lock:
        record.append(
            {
                "route": "open",
                "ms": opened,
                "status": rows[failed[0]]["status"] if failed else 200,
                "bot": slug,
                **({"error": "failed: " + ", ".join(failed)} if failed else {}),
            }
        )
    return list(futures.values())


def scenario(client: Client, bots: list, name: str, rounds: int, gap_ms: int) -> list:
    record: list = []
    lock = threading.Lock()
    asked: list[concurrent.futures.Future] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(bots) * 8) as pool:
        for _ in range(rounds):
            if name == "one-at-a-time":
                for bot in bots:
                    asked += open_bot(client, bot, record, lock, pool)
            else:
                opens = []
                for bot in bots:
                    opens.append(pool.submit(open_bot, client, bot, record, lock, pool))
                    time.sleep(gap_ms / 1000)  # flake-ok: bench script, the click cadence
                for future in opens:
                    asked += future.result()
        concurrent.futures.wait(asked)
        record.extend(client.drain_uncapped())
    return record


def summarize(record: list) -> dict:
    out: dict = {}
    for route in sorted({row["route"] for row in record}):
        rows = [row for row in record if row["route"] == route]
        values = sorted(row["ms"] for row in rows if _successful(row["status"]))
        summary = {"n": len(values), "errors": len(rows) - len(values)}
        if values:
            summary.update(
                {
                    "p50_ms": round(statistics.median(values)),
                    "p95_ms": round(values[min(len(values) - 1, int(len(values) * 0.95))]),
                    "max_ms": round(values[-1]),
                }
            )
        else:
            summary.update({"p50_ms": None, "p95_ms": None, "max_ms": None})
        out[route] = summary
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--bot-mb", default=BOT_MB, help="comma-separated chat file sizes")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--gap-ms", type=int, default=250)
    parser.add_argument("--busy-threads", type=int, default=0, help="GIL-busy gateway threads")
    args = parser.parse_args()
    if os.environ.get("KIROCREW_PERF_BOT_OPEN") != "1":
        sys.exit("opt-in measurement: set KIROCREW_PERF_BOT_OPEN=1 to run it")
    sys.path.insert(0, str(HERE.parents[1]))  # test/
    from real_data_home import refuse_real_home

    with tempfile.TemporaryDirectory(prefix="kirocrew-bot-open-") as home_dir:
        user_home = Path(home_dir)
        os.environ["HOME"] = str(user_home)  # flake-ok: bench script, children inherit it
        os.environ["USERPROFILE"] = str(user_home)  # flake-ok: bench script, children inherit it
        refuse_real_home(user_home, user_home / ".kiro")

        from kiro_crew.testing.harness import spawn_feature_gateway

        busy_flag = None
        if args.busy_threads > 0:
            busy_flag = busy_gateway(args.busy_threads, user_home / "bench-busy")
        sizes = [float(x) for x in args.bot_mb.split(",") if x.strip()]
        plan = {"counts": {**COUNTS, "bots": len(sizes)}}
        seeded: dict = {}
        report: dict = {
            "plan": plan,
            "bot_mb": sizes,
            "busy_threads": args.busy_threads,
        }
        with spawn_feature_gateway(
            "minimal",
            "reads",
            before_spawn=_seed(plan, seeded),
            timeout=600,  # flake-ok: bench script, the gateway start budget
        ) as gateway:
            client = Client(gateway.port, gateway.token)
            bots = seeded["bots"]
            for bot in bots:
                status, _, body = client.call("POST", f"/api/members/{bot['slug']}/thread")
                if status != 200 or not (body or {}).get("slot_key"):
                    raise SystemExit(f"thread open for {bot['slug']} answered {status}: {body}")
                bot["slot"] = body["slot_key"]
                bot["agent"] = body["member"]
            # A gateway that holds a chat saves it over the file, so the files grow under
            # a gateway that has not opened them, and the measured one reads them fresh.
            # One it restores can still be saved once, so a file it cut is grown again.
            gateway = gateway.restart()
            paths = [gateway.home / "sessions" / f"dashboard_{bot['slot']}.jsonl" for bot in bots]
            rows = [0] * len(paths)
            for _ in range(3):
                for i, (path, mb) in enumerate(zip(paths, sizes)):
                    if not path.exists() or path.stat().st_size < mb * 950_000:
                        rows[i] += grow_chat(path, int(mb * 1_000_000), seed=i)
                time.sleep(10)  # flake-ok: bench script, lets a pending save land first
            gateway = gateway.restart()
            grown = [
                {"bot": bot["slug"], "mb": round(path.stat().st_size / 1e6, 1), "rows": n}
                for bot, path, n in zip(bots, paths, rows)
            ]
            short = [
                grown_row for grown_row, mb in zip(grown, sizes) if grown_row["mb"] < mb * 0.95
            ]
            if short:
                raise SystemExit(f"chat files were rewritten under the bench: {short}")
            report["grown"] = grown
            client = Client(gateway.port, gateway.token, ReadGate())
            # One unmeasured pass so every measured open finds the restored slots.
            scenario(client, bots, "one-at-a-time", 1, args.gap_ms)
            if busy_flag is not None:
                busy_flag.write_text("on")
            if hasattr(os, "getloadavg"):
                report["load_1m_before"] = os.getloadavg()[0]
            for name in ("one-at-a-time", "switching"):
                record = scenario(client, bots, name, args.rounds, args.gap_ms)
                report[name] = summarize(record)
                print(json.dumps({"scenario": name, **report[name]}), flush=True)
            if hasattr(os, "getloadavg"):
                report["load_1m_after"] = os.getloadavg()[0]
            if busy_flag is not None:
                busy_flag.unlink()
        args.out.write_text(json.dumps(report, indent=1), encoding="utf-8")
        return 0


if __name__ == "__main__":
    sys.exit(main())
