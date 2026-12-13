#!/usr/bin/env python3
"""Measure offline ACP import, initialize, session creation, and first Echo."""
from __future__ import annotations

import argparse
import json
import os
import queue
import re
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

IMPORTS = ("acp_server", "acp_session_state", "mcp_client", "mode_router", "native_tools")
IMPORT_TIME = re.compile(r"import time:\s+(\d+)\s*\|\s*(\d+)\s*\|\s+kiro_byo\.(?:\w+\.)*(\w+)$")


def benchmark(source: Path, samples: int, output: Path) -> dict:
    env = {**os.environ, "PYTHONPATH": str(source / "src"), "KIRO_BYO_RUNTIME_TRACE": "off"}

    def run_import(home: Path) -> dict:
        completed = subprocess.run(
            [sys.executable, "-X", "importtime", "-c", "import kiro_byo.acp.acp_server"],
            cwd=source, env={**env, "KIRO_BYO_HOME": str(home)},
            capture_output=True, text=True, timeout=10, check=True,
        )
        rows = {}
        for line in completed.stderr.splitlines():
            match = IMPORT_TIME.fullmatch(line)
            if match and match[3] in IMPORTS:
                rows[match[3]] = {"self_ms": int(match[1]) / 1000, "cumulative_ms": int(match[2]) / 1000}
        return rows

    def run_acp(home: Path) -> dict:
        started = time.perf_counter()
        proc = subprocess.Popen(
            [sys.executable, "-u", "-m", "kiro_byo", "acp"], cwd=source,
            env={**env, "KIRO_BYO_HOME": str(home)}, text=True, encoding="utf-8",
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        assert proc.stdin and proc.stdout
        frames: queue.Queue = queue.Queue()

        def drain():
            with proc.stdout:
                for line in proc.stdout:
                    frames.put(json.loads(line))
            frames.put(None)

        reader = threading.Thread(target=drain, daemon=True)
        reader.start()

        def request(number, method, params):
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": number,
                                         "method": method, "params": params}) + "\n")
            proc.stdin.flush()
            deadline = time.monotonic() + 10
            while True:
                frame = frames.get(timeout=max(0.0, deadline - time.monotonic()))
                if frame is None:
                    raise RuntimeError("ACP child exited before replying")
                if frame.get("id") == number:
                    if "error" in frame:
                        raise RuntimeError(frame["error"])
                    return frame["result"]

        try:
            request(1, "initialize", {"protocolVersion": 1, "clientCapabilities": {}})
            ready = time.perf_counter()
            session = request(2, "session/new", {"cwd": str(home), "mcpServers": []})
            created = time.perf_counter()
            reply = request(3, "session/prompt", {
                "sessionId": session["sessionId"], "prompt": [{"type": "text", "text": "offline"}],
            })
            if reply.get("stopReason") != "end_turn":
                raise RuntimeError("first offline request did not complete")
            ended = time.perf_counter()
            proc.stdin.close()
            if proc.wait(timeout=10):
                raise RuntimeError("ACP child returned an error on shutdown")
            return {"ready_ms": (ready - started) * 1000, "session_new_ms": (created - ready) * 1000,
                    "first_prompt_ms": (ended - created) * 1000, "total_ms": (ended - started) * 1000}
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=3)
            reader.join(timeout=3)
            proc.stdin.close()

    # Warm bytecode and page cache equally. Every measured process and app home
    # is fresh, and Echo makes no network or credential call.
    with tempfile.TemporaryDirectory(prefix="byo-acp-measure-") as directory:
        root = Path(directory)
        run_import(root)
        warm_home = root / "warmup"
        warm_home.mkdir()
        run_acp(warm_home)
        imports, acp = [], []
        for number in range(samples):
            home = root / str(number)
            home.mkdir()
            imports.append(run_import(home))
            acp.append(run_acp(home))
    result = {
        "python": sys.version.split()[0], "samples": samples,
        "import_median": {name: {key: round(statistics.median(values), 3) for key in ("self_ms", "cumulative_ms")
                                  if (values := [row[name][key] for row in imports if name in row])}
                          for name in IMPORTS},
        "acp_median_ms": {key: round(statistics.median(row[key] for row in acp), 3) for key in acp[0]},
        "import_samples": imports, "acp_samples": acp,
    }
    output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Core source root")
    parser.add_argument("output", type=Path)
    parser.add_argument("--samples", type=int, default=9)
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("--samples must be positive")
    result = benchmark(args.source.resolve(), args.samples, args.output)
    print(json.dumps(result["acp_median_ms"]))


if __name__ == "__main__":
    main()
