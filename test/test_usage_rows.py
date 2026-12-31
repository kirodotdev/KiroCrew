"""``kiro_crew.usage_rows``: the usage store's read path, outside the dashboard handlers.

``kirocrew usage`` reads the per-turn shards through this module so that it never imports
``kiro_crew.dashboard.handlers``, whose package ``__init__`` loads about 1,800 modules, or
the dashboard's chat persistence layer. The first check holds that line in a fresh
interpreter, since the warm test process already holds both. The second holds the
dashboard's own read to the usage facade's patch seams. Every clock either reads is frozen
at the one instant the rows are seeded at, so neither depends on when it runs.
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from kiro_crew import usage_rows
from kiro_crew.dashboard.handlers import usage as usage_mod
from kiro_crew.dashboard.handlers import usage_series as series_mod
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import default_timeout

#: The one LOCAL wall time both tests seed their rows at and freeze their clocks to.
FROZEN_LOCAL = datetime(2026, 11, 14, 12, 0)

#: What a ``kirocrew usage`` view must not load, whatever rows the store holds.
_NOT_LOADED = (
    "kiro_crew.dashboard.handlers",
    "kiro_crew.dashboard.handlers.usage",
    "kiro_crew.dashboard.handlers.usage_series",
    "kiro_crew.dashboard.chat_persistence",
    "aiohttp",
)

#: Freezes every clock the views read at ``FROZEN_LOCAL``, seeds a data home with rows
#: stamped at that instant that reach every reader the views call (a Bot's chat, a
#: sub-agent run, an effort level), runs each view, and prints which of ``_NOT_LOADED``
#: loaded. The views' own output goes to a buffer.
_CHILD = """
import argparse, contextlib, io, json, sys
from pathlib import Path

import pytest

from kiro_crew import cli_commands_usage, cli_parser_gateway, usage_rows
from kiro_crew.testing.clock import ManualClock

clock = ManualClock(start=FROZEN_LOCAL.timestamp())
patches = pytest.MonkeyPatch()
clock.install(patches, cli_commands_usage, time=False, datetime=True)
clock.install(patches, usage_rows, time=True, datetime=True)

home = Path(sys.argv[1])
stamp = FROZEN_LOCAL.astimezone()
shard = home / "usage" / "tokens" / f"{FROZEN_LOCAL:%Y-%m-%d}.jsonl"
shard.parent.mkdir(parents=True)
base = {"_type": "tokens", "ts": stamp.isoformat(), "provider": "acp", "model": "model-a",
        "input": 3, "output": 4, "credits": 1.5, "stop_reason": "end_turn"}
rows = [
    {**base, "slot": "member-ops.memory-member-ops-1a2b", "agent": "kirocrew-mate-conductor",
     "reasoning_effort": "high"},
    {**base, "slot": "subagent:run-1", "agent": "kirocrew", "surface": "subagent",
     "reasoning_effort": "low"},
]
shard.write_text("".join(json.dumps(r) + "\\n" for r in rows), encoding="utf-8")

root = argparse.ArgumentParser(prog="kirocrew")
cli_parser_gateway.register_usage_parser(root.add_subparsers(dest="command"))
out = io.StringIO()
with contextlib.redirect_stdout(out):
    for argv in (
        ["--days", "1"],
        ["--days", "1", "--by", "effort", "--json"],
        ["--days", "1", "--by", "session"],
        ["--days", "1", "models", "--by-effort"],
    ):
        cli_commands_usage._usage_report(root.parse_args(["usage", *argv]))
assert "high" in out.getvalue() and "model-a" in out.getvalue(), out.getvalue()
print(repr([m for m in NOT_LOADED if m in sys.modules]))
"""


def _child_code() -> str:
    """The child's source, with its two constants bound ahead of it."""
    head = "import datetime\n"
    head += f"NOT_LOADED = {_NOT_LOADED!r}\nFROZEN_LOCAL = {FROZEN_LOCAL!r}\n"
    return head + _CHILD


def test_every_usage_view_reads_the_store_without_the_dashboard_handlers(tmp_path: Path) -> None:
    import kiro_crew

    home = tmp_path / "home"
    env = {
        **os.environ,
        # The tree under test, not an installed copy, and a data home of its own.
        "PYTHONPATH": str(Path(kiro_crew.__file__).resolve().parents[1]),
        "KIROCREW_HOME": str(home),
    }
    res = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", _child_code(), home],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
        cwd=tmp_path,
        env=env,
    )

    assert res.returncode == 0, res.stderr
    assert ast.literal_eval(res.stdout.strip().splitlines()[-1]) == []


def test_a_channel_rule_patched_through_the_facade_reaches_the_charts_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The chart reads its rows with the facade's ``usage_channel_of``; the CLI with its own.

    The scan cache keys on the classifier, so a changed rule is never answered from
    rows another rule classified.
    """
    clock = ManualClock(start=FROZEN_LOCAL.timestamp())
    clock.install(monkeypatch, usage_mod, time=False, datetime=True)
    clock.install(monkeypatch, usage_rows, time=True, datetime=True)
    shard_dir = tmp_path / "tokens"
    shard_dir.mkdir()
    stamp = FROZEN_LOCAL.astimezone()
    record = {"_type": "tokens", "ts": stamp.isoformat(), "slot": "chat-1-1", "credits": 1.0}
    (shard_dir / f"{FROZEN_LOCAL:%Y-%m-%d}.jsonl").write_text(json.dumps(record) + "\n", "utf-8")
    monkeypatch.setattr(usage_mod, "_TOKEN_USAGE_DIR", shard_dir)
    monkeypatch.setattr(usage_rows, "_SCAN_CACHE", None)
    monkeypatch.setattr(usage_rows, "_SCAN_CACHE_KEY", None)

    assert [r.channel for r in series_mod.load_rows().rows] == ["dashboard"]
    monkeypatch.setattr(usage_mod, "usage_channel_of", lambda slot, agent="": "cron")

    assert [r.channel for r in series_mod.load_rows().rows] == ["cron"]
    assert series_mod._row_from(record, None).channel == "cron"
    assert usage_rows._row_from(record).channel == "dashboard"
