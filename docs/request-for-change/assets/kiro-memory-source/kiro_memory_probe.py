#!/usr/bin/env python3
"""Probe the Kiro agent engine's session-less memory requests on a TEST pod.

Read-only by default. It starts its own engine process (``kiro-cli acp
--agent-engine v3``), sends ``initialize``, then the session-less requests
``_kiro/memory/list``, ``_kiro/memory/get`` and ``_kiro/memory/getSyncStatus``,
records shapes and timings, and stops the process.

It prints and stores no memory text except for made-up memories, whose title
starts with ``kc-test-``. For every other memory it records field names, value
types and lengths only.

With ``--write-pass`` it also creates, edits and deletes made-up ``kc-test-``
memories, and sends made-up inputs that each engine write refusal should
answer. It touches no memory it did not create.

With no action flag it does nothing. Stdlib only.
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
import hashlib

TEST_PREFIX = "kc-test-"
#: The read methods. Any other ``_kiro/memory/*`` method a run sends is a write.
READ_METHODS = frozenset(("_kiro/memory/list", "_kiro/memory/get", "_kiro/memory/getSyncStatus"))
#: Crew's process-level memory statement (``kas_memory`` / #46180): the same
#: whatever the switch says.
CREW_INIT_MEMORY = {"mode": "disabled", "reflection": False}
#: What a provider in ``replace`` mode adds (``harness_pin``): the control case.
OPT_OUT = {"userMemoryOptIn": {"enabled": False}}
#: Engine error texts that carry no memory data (read in the 0.66.157 engine).
KNOWN_ERRORS = frozenset(
    (
        "Memory is not enabled.",
        "No memories are available for this sign-in.",
        "Sign in to Kiro to send a prompt.",
        "Method not found",
    )
)


# ---------------------------------------------------------------- arguments


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="kiro_memory_probe.py",
        description="Session-less Kiro memory probe for a signed-in TEST pod. Does nothing without --run.",
        allow_abbrev=False,
    )
    p.add_argument("--run", action="store_true", help="start an engine and send the probe requests")
    p.add_argument("--label", default="", help="run label written into the result, e.g. switch-on")
    p.add_argument(
        "--init",
        choices=("crew", "optout", "bare"),
        default="crew",
        help="initialize settings: crew = what Crew sends; optout = crew plus userMemoryOptIn false; bare = none",
    )
    p.add_argument("--repeat", type=int, default=20, help="timed calls per measured request (default 20)")
    p.add_argument("--out", default="", help="result file (JSON); default ./results/<label>-<time>.json")
    p.add_argument("--seed", type=int, default=0, help="import this many made-up kc-test- memories first (writes; at most 1000)")
    p.add_argument(
        "--write-pass",
        action="store_true",
        help="also create, edit and delete made-up kc-test- memories and probe each write refusal (writes; off by default)",
    )
    p.add_argument("--run-id", default="", help="one id shared by every step of one kit run (run_section9.sh sets it)")
    p.add_argument("--kiro-cli", default="kiro-cli", help="kiro-cli path on the pod")
    p.add_argument("--timeout", type=float, default=60.0, help="seconds to wait for one answer")
    ns = p.parse_args(argv)  # unknown flags: argparse exits 2
    if ns.repeat < 1 or ns.repeat > 200:
        p.error("--repeat must be 1..200")
    # The pinned engine refuses a write past 1,000 memories (remainingWriteCapacity).
    if ns.seed < 0 or ns.seed > 1000:
        p.error("--seed must be 0..1000")
    if (ns.seed or ns.write_pass) and not ns.run:
        p.error("--seed and --write-pass need --run")
    # Every step of one kit run carries one id, so a file of another run is never read as this one's.
    if ns.run and not ns.run_id.strip():
        p.error("--run needs --run-id (run_section9.sh sets it; by hand, the README's $RUN)")
    return ns


# ---------------------------------------------------------------- safety


def refuse_unless_test_pod() -> None:
    if os.environ.get("KC_TEST_POD") != "1":
        sys.exit("refused: set KC_TEST_POD=1 on a signed-in TEST pod")
    # A pod for this test runs no Kiro Crew of its own under this HOME's
    # ``.kiro/crew/memory.db``; a person's everyday machine usually does.
    if (Path.home() / ".kiro" / "crew" / "memory.db").exists() and os.environ.get("KC_ALLOW_CREW_HOME") != "1":
        sys.exit("refused: this HOME holds Kiro Crew data; run on a throwaway TEST pod")


def error_line(exc: BaseException) -> str:
    """Only the type and an HTTP or JSON-RPC status: never a message, URL or header."""
    status = getattr(exc, "code", None)
    return f"{type(exc).__name__}" + (f" status={status}" if isinstance(status, int) else "")


# ---------------------------------------------------------------- engine


class Engine:
    def __init__(self, cli: str, timeout: float) -> None:
        exe = shutil.which(cli) or cli
        self.proc = subprocess.Popen(
            [exe, "acp", "--agent-engine", "v3"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
        )
        self.timeout = timeout
        self.next_id = 0
        self.answers: dict[int, "queue.Queue[dict]"] = {}
        self.notices: list[dict[str, Any]] = []
        #: How many times each method was sent this run, so the file says what it did.
        self.sent: dict[str, int] = {}
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if "id" in msg and "method" in msg:
                # The engine asks the client something (a file, a permission): refuse it.
                self._write({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "not supported"}})
            elif "id" in msg:
                q = self.answers.get(msg["id"])
                if q is not None:
                    q.put(msg)
            elif str(msg.get("method", "")).startswith("_kiro/memory/"):
                self.notices.append({"method": msg["method"], "at": time.time(), "shape": shape(msg.get("params"))})

    def _write(self, msg: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()

    def call(self, method: str, params: dict[str, Any]) -> tuple[float, dict[str, Any]]:
        self.next_id += 1
        rid = self.next_id
        q: "queue.Queue[dict]" = queue.Queue()
        self.answers[rid] = q
        start = time.perf_counter()
        self._write({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        # Counted once the request is written and flushed: it may have changed the account.
        self.sent[method] = self.sent.get(method, 0) + 1
        try:
            msg = q.get(timeout=self.timeout)
        except queue.Empty:
            return (time.perf_counter() - start) * 1000, {"timeout": True}
        finally:
            self.answers.pop(rid, None)
        return (time.perf_counter() - start) * 1000, msg

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def init_params(kind: str) -> dict[str, Any]:
    settings: dict[str, Any] = {}
    if kind in ("crew", "optout"):
        settings["memory"] = dict(CREW_INIT_MEMORY)
    if kind == "optout":
        settings.update(OPT_OUT)
    caps: dict[str, Any] = {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}
    if settings:
        caps["_meta"] = {"kiro": {"settings": settings}}
    return {"protocolVersion": 1, "clientInfo": {"name": "kc-memory-probe", "version": "0"}, "clientCapabilities": caps}


# ---------------------------------------------------------------- redaction


#: Scope names stored as they are: the default scopes and the made-up repo.
KEPT_SCOPES = frozenset(("Global", "UNKNOWN", "repo:github/kc-test/probe"))
#: Containers whose keys are data (scope names, metadata keys), not engine field names.
DATA_KEYED = frozenset(("byScope", "metadata"))
#: What an engine field name looks like. A key of any other form (a scope, an id, text) is data.
FIELD_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}\Z")
#: A one-word status value as engines state them ("off", "not-configured"); other text is a shape.
WORD = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,31}\Z")
#: An engine name or version as engines state them ("@kiro/agent", "0.66.157"); other text is a shape.
VERSION_LIKE = re.compile(r"@?[A-Za-z0-9][A-Za-z0-9._+-]*(/[A-Za-z0-9][A-Za-z0-9._+-]*)?\Z")


def hashed(key: str) -> str:
    return key if key in KEPT_SCOPES else "sha256:" + hashlib.sha256(key.encode()).hexdigest()[:10]


def safe_key(key: Any, data_keyed: bool = False) -> str:
    """An engine field name as it is; a key that is data (by its container or its form) hashed."""
    key = str(key)
    return hashed(key) if data_keyed or not FIELD_NAME.match(key) else key


def shape(value: Any, data_keyed: bool = False) -> Any:
    """Field names, value types and lengths: no text. Keys that are data are hashed."""
    if isinstance(value, dict):
        return {safe_key(k, data_keyed): shape(v, str(k) in DATA_KEYED) for k, v in value.items()}
    if isinstance(value, list):
        return {"list": len(value), "first": shape(value[0]) if value else None}
    if isinstance(value, str):
        return f"str[{len(value)}]"
    return type(value).__name__


def safe_value(value: Any, data_keyed: bool = False) -> Any:
    """A status or count answer: numbers, booleans and one-word values as they are; other text as
    its shape; keys as in ``shape``."""
    if isinstance(value, dict):
        return {safe_key(k, data_keyed): safe_value(v, str(k) in DATA_KEYED) for k, v in value.items()}
    if isinstance(value, list):
        return [safe_value(v) for v in value]
    if isinstance(value, str):
        return value if WORD.match(value) else shape(value)
    return value


def safe_memory(m: Any) -> Any:
    """A made-up memory as it is; any other memory as its shape only."""
    if isinstance(m, dict) and str(m.get("title", "")).startswith(TEST_PREFIX):
        return m
    return shape(m)


def outcome(msg: dict[str, Any]) -> dict[str, Any]:
    if msg.get("timeout"):
        return {"outcome": "timeout"}
    if "error" in msg:
        err = msg["error"] or {}
        # Keep the text only when it is one the engine writes without memory data.
        text = str(err.get("message", ""))
        return {"outcome": "error", "code": err.get("code"), "message": text if text in KNOWN_ERRORS else "withheld"}
    return {"outcome": "ok"}


def percentiles(ms: list[float]) -> dict[str, float]:
    s = sorted(ms)
    pick = lambda q: round(s[min(len(s) - 1, int(q * len(s)))], 1)  # noqa: E731
    return {"n": len(s), "p50": pick(0.50), "p95": pick(0.95), "max": round(s[-1], 1)}


# ---------------------------------------------------------------- seeding (writes, opt-in)


def made_up(i: int) -> dict[str, Any]:
    return {
        "memoryType": "USER_PREFERENCE" if i % 2 else "SEMANTIC",
        "scope": "Global" if i % 2 else "repo:github/kc-test/probe",
        "title": f"{TEST_PREFIX}{i:04d}",
        "summary": f"Made-up probe memory {i}.",
        "content": f"Made-up content for probe memory {i}. Nothing real.",
    }


def seed(engine: Engine, n: int) -> dict[str, Any]:
    content = "".join(json.dumps(made_up(i)) + "\n" for i in range(n))
    ms, msg = engine.call("_kiro/memory/import", {"content": content})
    body = msg.get("result") or {}
    return {"ms": round(ms, 1), **outcome(msg), "counts": safe_value(body.get("counts"))}


def safe_counts(counts: Any) -> Any:
    """Type counts as they are; scope keys other than the kept ones hashed."""
    if not isinstance(counts, dict):
        return shape(counts)
    by_scope = counts.get("byScope")
    if not isinstance(by_scope, dict):
        by_scope = {}
    return {"byType": safe_value(counts.get("byType")), "byScope": {hashed(str(k)): safe_value(v) for k, v in by_scope.items()}}


# ---------------------------------------------------------------- write pass (writes, opt-in)


def write_refusal(msg: dict[str, Any]) -> dict[str, Any]:
    """A write answer in full: the pass sends made-up text only, so the engine's reply holds no real memory."""
    if msg.get("timeout"):
        return {"outcome": "timeout"}
    if "error" in msg:
        err = msg["error"] or {}
        return {"outcome": "error", "code": err.get("code"), "message": str(err.get("message", ""))[:300], "data": safe_value(err.get("data"))}
    return {"outcome": "ok", "result": shape(msg.get("result"))}


def dig_outcome(row: dict[str, Any], step: str) -> Any:
    return (row.get(step) or {}).get("outcome")


def write_pass(engine: Engine, repeat: int, out: dict[str, Any]) -> dict[str, Any]:
    """Create, edit and delete made-up memories, then probe each refusal. Touches only ids it created."""
    # Filled in place, so a pass that fails partway keeps every finished round trip.
    out.update({"round_trips": [], "refusals": {}})
    stamp = time.strftime("%H%M%S", time.gmtime())
    for i in range(repeat):
        title = f"{TEST_PREFIX}write-{stamp}-{i:02d}"
        row: dict[str, Any] = {}
        ms, msg = engine.call(
            "_kiro/memory/create",
            {"memoryType": "USER_PREFERENCE", "scopes": ["Global"], "title": title, "summary": "Made-up write probe.", "content": "Made-up text."},
        )
        row["create_ms"] = round(ms, 1)
        made = (msg.get("result") or {}).get("id")
        if not made:
            row["create"] = write_refusal(msg)
            if row["create"]["outcome"] == "ok":
                row["create"]["outcome"] = "ok_no_id"  # answered, but nothing to edit, delete or time
            out["round_trips"].append(row)
            continue
        _, got = engine.call("_kiro/memory/get", {"id": made})
        before = ((got.get("result") or {}).get("memory") or {}).get("updatedAt")
        ms, msg = engine.call("_kiro/memory/update", {"id": made, "summary": "Made-up write probe, edited.", "content": "Made-up text, edited."})
        row["update_ms"] = round(ms, 1)
        row["update"] = write_refusal(msg)
        _, got = engine.call("_kiro/memory/get", {"id": made})
        after = (got.get("result") or {}).get("memory") or {}
        row["updatedAt_moved"] = before is not None and after.get("updatedAt") != before
        row["updatedAt_shape"] = shape(after.get("updatedAt"))
        ms, msg = engine.call("_kiro/memory/delete", {"id": made})
        row["delete_ms"] = round(ms, 1)
        row["delete"] = write_refusal(msg)
        _, gone = engine.call("_kiro/memory/get", {"id": made})
        row["get_after_delete"] = write_refusal(gone)
        out["round_trips"].append(row)
    # Only a write that answered ok is timed; a refused or timed-out one is
    # counted in timings_failed, so a timeout never reads as a write latency.
    timings: dict[str, list[float]] = {k: [] for k in ("create_ms", "update_ms", "delete_ms")}
    failed: dict[str, int] = {}
    for r in out["round_trips"]:
        for step in ("create", "update", "delete"):
            key = step + "_ms"
            if key not in r:
                continue
            ok = step not in r if step == "create" else dig_outcome(r, step) == "ok"
            if ok:
                timings[key].append(r[key])
            else:
                failed[key] = failed.get(key, 0) + 1
    out["timings_ms"] = {k: percentiles(v) for k, v in timings.items() if v}
    out["timings_failed"] = failed

    # Each refusal: made-up input only. The credential-shaped text is built at run time.
    fake_secret = "gh" + "p_" + "A1b2C3d4" * 4 + "E5f6"
    base = {"memoryType": "USER_PREFERENCE", "scopes": ["Global"], "summary": "Made-up refusal probe.", "content": "Made-up text."}
    probes = {
        "title-shape": {**base, "title": f"{TEST_PREFIX}has a space"},
        "title-too-long": {**base, "title": TEST_PREFIX + "x" * 60},
        "summary-too-long": {**base, "title": f"{TEST_PREFIX}r-summary", "summary": "s" * 251},
        "content-too-long": {**base, "title": f"{TEST_PREFIX}r-content", "content": "c" * 20001},
        "secret-blocked": {**base, "title": f"{TEST_PREFIX}r-secret", "content": f"token {fake_secret}"},
        "fact-global": {**base, "memoryType": "SEMANTIC", "title": f"{TEST_PREFIX}r-fact-global"},
        "missing-field": {"memoryType": "USER_PREFERENCE", "scopes": ["Global"], "title": f"{TEST_PREFIX}r-missing"},
    }
    for name, params in probes.items():
        _, msg = engine.call("_kiro/memory/create", params)
        out["refusals"][name] = write_refusal(msg)
        made = (msg.get("result") or {}).get("id")
        if made:  # an accepted probe is removed again, and the delete's own answer kept
            _, gone = engine.call("_kiro/memory/delete", {"id": made})
            out["refusals"][name]["cleanup"] = write_refusal(gone)["outcome"]
    _, msg = engine.call("_kiro/memory/delete", {"id": f"{TEST_PREFIX}no-such-id"})
    out["refusals"]["unknown-id"] = write_refusal(msg)
    return out


# ---------------------------------------------------------------- the probe


def probe(ns: argparse.Namespace, result: dict[str, Any]) -> dict[str, Any]:
    """Fill *result* in place, so a run that fails partway still keeps what it did."""
    result.update({"run_id": ns.run_id, "label": ns.label, "init": ns.init, "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
    engine = Engine(ns.kiro_cli, ns.timeout)
    try:
        ms, msg = engine.call("initialize", init_params(ns.init))
        result["initialize"] = {"ms": round(ms, 1), **outcome(msg)}
        if outcome(msg)["outcome"] != "ok":
            return result
        caps = (msg.get("result") or {}).get("agentCapabilities") or {}
        # Which engine answered (§9 item 7): its own name and version, as it states them.
        info = (msg.get("result") or {}).get("agentInfo") or {}
        result["engine_info"] = {
            k: (v if isinstance(v, str) and VERSION_LIKE.match(v) else shape(v)) for k, v in info.items() if k in ("name", "version", "title")
        } if isinstance(info, dict) else shape(info)
        result["engine_memory_methods"] = sorted(m for m in json.dumps(caps).split('"') if m.startswith("_kiro/memory/"))
        if ns.seed:
            result["seed"] = seed(engine, ns.seed)

        ms, msg = engine.call("_kiro/memory/getSyncStatus", {})
        result["sync_status_first"] = {"ms": round(ms, 1), **outcome(msg), "value": safe_value(msg.get("result")) if "result" in msg else None}

        ms, msg = engine.call("_kiro/memory/list", {"limit": 100})
        first = {"ms": round(ms, 1), **outcome(msg)}
        body = msg.get("result") or {}
        if first["outcome"] == "ok":
            first["shape"] = shape({k: v for k, v in body.items() if k not in ("memories", "counts")})
            first["total"] = body.get("total")
            first["counts"] = safe_counts(body.get("counts"))
            memories = body.get("memories") or []
            first["entry_shape"] = shape(memories[0]) if memories else None
            first["made_up_entries"] = [safe_memory(m) for m in memories if str(m.get("title", "")).startswith(TEST_PREFIX)][:3]
        result["list_first"] = first

        timings: dict[str, list[float]] = {"list_100": [], "list_all_pages": [], "get": [], "getSyncStatus": []}
        failed: dict[str, int] = {}

        def sample(key: str, ms: float, ok: bool) -> None:
            # A call that failed or timed out is counted apart, never timed: a
            # timeout would otherwise read as a 60-second latency.
            if ok:
                timings[key].append(ms)
            else:
                failed[key] = failed.get(key, 0) + 1

        pick_id = None
        for _ in range(ns.repeat):
            ms, msg = engine.call("_kiro/memory/list", {"limit": 100})
            first_ok = outcome(msg)["outcome"] == "ok"
            sample("list_100", ms, first_ok)
            mems = (msg.get("result") or {}).get("memories") or []
            for m in mems:
                if str(m.get("title", "")).startswith(TEST_PREFIX):
                    pick_id = pick_id or m.get("id")
            # Walk every page once per repeat: the 1,000 / 1,200 numbers. A walk
            # in which any page failed or timed out is counted apart, not timed.
            start, cursor, pages = time.perf_counter(), (msg.get("result") or {}).get("nextCursor"), 1
            all_ok = first_ok
            while all_ok and cursor and pages < 20:
                _, page = engine.call("_kiro/memory/list", {"limit": 100, "cursor": cursor})
                all_ok = outcome(page)["outcome"] == "ok"
                cursor, pages = (page.get("result") or {}).get("nextCursor"), pages + 1
            sample("list_all_pages", ms + (time.perf_counter() - start) * 1000, all_ok)
            ms, msg = engine.call("_kiro/memory/getSyncStatus", {})
            sample("getSyncStatus", ms, outcome(msg)["outcome"] == "ok")
        if pick_id:
            for _ in range(ns.repeat):
                ms, msg = engine.call("_kiro/memory/get", {"id": pick_id})
                sample("get", ms, outcome(msg)["outcome"] == "ok")
            result["get_made_up"] = {**outcome(msg), "memory": safe_memory((msg.get("result") or {}).get("memory"))}
        result["timings_failed"] = failed
        result["timings_ms"] = {k: percentiles(v) for k, v in timings.items() if v}
        if ns.write_pass:
            write_pass(engine, min(ns.repeat, 10), result.setdefault("write_pass", {}))
        time.sleep(1.0)  # let a trailing _kiro/memory/changed or syncStatus notice arrive
        result["notices"] = engine.notices
    finally:
        engine.stop()
        # Every method this run sent, counted, and the writes among them: a file
        # from a --seed or --write-pass run says what it did to the account.
        result["methods_sent"] = dict(sorted(engine.sent.items()))
        result["write_methods_sent"] = sorted(m for m in engine.sent if m.startswith("_kiro/memory/") and m not in READ_METHODS)
    return result


def main(argv: list[str]) -> int:
    ns = parse_args(argv)
    if not ns.run:
        print("nothing to do: pass --run (see --help)")
        return 0
    refuse_unless_test_pod()
    record: dict[str, Any] = {"probe": {}}
    try:
        probe(ns, record["probe"])
    except (Exception, KeyboardInterrupt) as exc:  # noqa: BLE001 -- the file must still be written
        # Keep the partial result, methods_sent included, beside the error.
        record["probe"]["error"] = error_line(exc)
        if isinstance(exc, KeyboardInterrupt):
            write_record(ns, record)
            raise
    write_record(ns, record)
    return 0


def write_record(ns: argparse.Namespace, record: dict[str, Any]) -> None:
    out = Path(ns.out) if ns.out else Path("results") / f"{ns.label or 'run'}-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {out}")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
