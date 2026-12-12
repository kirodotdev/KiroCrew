"""Sample the gateway with py-spy and fold its GIL-holding stacks into named phases.

``py-spy record --gil --format raw`` writes one folded stack per line with a sample
count. Each stack goes to the FIRST phase in :data:`PHASES` whose marker appears in
any of its frames, so the narrow costs (config load, path checks, JSON) are carved
out of the wide ones (the turn build, the start) that call them. A phase's share
times the scenario's gateway CPU gives CPU-seconds for that phase.
"""

from __future__ import annotations

import collections
import os
import shutil
import signal
import subprocess
from pathlib import Path
from typing import Optional

#: (phase, frame substrings). Order is priority: leaves first, wide phases last.
PHASES: list[tuple[str, tuple[str, ...]]] = [
    ("config_load", ("KiroCrewConfig.load", "read_config_document", "build_config (")),
    (
        "sensitive_paths",
        ("security/paths", "sensitive_home_dirs", "is_sensitive_path", "paths_resolver"),
    ),
    (
        "spec_reads",
        ("agent_discovery", "agent_spec_format", "read_agent_spec", "agent_spec_generation"),
    ),
    ("mcp_list", ("mcp_listing", "mcp_gateway/", "list_mcp", "mcp_config")),
    ("history_index", ("history", "session_storage", "_save_slot_to_history")),
    ("session_memory", ("memory/", "memory_db", "embedding", "vector")),
    ("crew_log", ("crew_log/",)),
    ("json", ("json/decoder", "json/encoder", "json/__init__", "orjson")),
    ("session_extras", ("session_extras",)),
    ("build_session_context", ("build_session_context", "context_assembly/", "context_blocks")),
    ("build_message", ("build_message (",)),
    ("acp_reader", ("_reader_loop", "acp/transport", "acp/client")),
    ("start_runtime", ("runtime_start", "chat_share", "runtime_ownership", "get_or_create")),
    ("stream_sse", ("chat_send", "stream (", "dashboard/ws", "slots_push")),
    ("http", ("aiohttp/web_protocol", "aiohttp/web_app", "aiohttp/http_parser")),
    ("logging", ("logging/__init__",)),
    ("asyncio_loop", ("asyncio/base_events", "asyncio/events", "selectors.py")),
]


#: Samples per second. ``report.phase_split`` turns a sample count into CPU-s with it.
RATE = 100


def find_py_spy() -> Optional[str]:
    explicit = os.environ.get("RF_BENCH_PY_SPY")
    if explicit and Path(explicit).is_file():
        return explicit
    return shutil.which("py-spy") or next(
        (str(p) for p in (Path.home() / ".local/share/rf-bench-tools/bin/py-spy",) if p.is_file()),
        None,
    )


class Sampler:
    """``py-spy record`` attached to ``pid`` for the life of the ``with`` block."""

    def __init__(self, pid: int, out: Path, rate: int = RATE) -> None:
        self.out = out
        self._cmd: Optional[list[str]] = None
        spy = find_py_spy()
        if spy:
            self._cmd = [
                spy,
                "record",
                "--pid",
                str(pid),
                "--gil",
                "--nonblocking",
                "--rate",
                str(rate),
                "--format",
                "raw",
                "--output",
                str(out),
            ]
        self._proc: Optional[subprocess.Popen[bytes]] = None

    def __enter__(self) -> "Sampler":
        if self._cmd:
            self._proc = subprocess.Popen(
                self._cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
        return self

    def __exit__(self, *_exc: object) -> None:
        if self._proc is None:
            return
        self._proc.send_signal(signal.SIGINT)
        try:
            self._proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            self._proc.wait(timeout=10)


def fold(raw: Path) -> tuple[int, dict[str, int], list[tuple[str, int]]]:
    """``(total samples, samples per phase, top leaf frames)`` of one raw file."""
    phase: collections.Counter[str] = collections.Counter()
    leaves: collections.Counter[str] = collections.Counter()
    total = 0
    if not raw.is_file():
        return 0, {}, []
    with raw.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            stack, _, count = line.rstrip().rpartition(" ")
            try:
                n = int(count)
            except ValueError:
                continue
            total += n
            frames = stack.split(";")
            hit = "other"
            for name, markers in PHASES:
                if any(m in fr for fr in frames for m in markers):
                    hit = name
                    break
            phase[hit] += n
            kc = [fr.split(" (")[0] for fr in frames if "kiro_crew" in fr]
            leaves[kc[-1] if kc else frames[-1].split(" (")[0]] += n
    return total, dict(phase), leaves.most_common(12)
