"""A headless run counts its credits without the dashboard handlers package.

``kirocrew chat --headless`` sums its run's credits from the per-turn usage shards on each
poll (``cli_chat_headless.usage_credits``). The read is ``usage_rows.slot_turn_rows``,
outside ``kiro_crew.dashboard.handlers``, so the run does not import that package to count
what it spent. The first check holds that line in a fresh interpreter, since the warm test
process already holds the package. The second holds the dashboard's read of one session
(``usage.slot_turn_usage``) to the usage facade's directory and clock, and the third holds
a window that names its end to that end. The clocks the reads take are frozen, and every
row's stamp is derived from ``FROZEN_LOCAL``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from kiro_crew import usage_rows
from kiro_crew.dashboard.handlers import usage as usage_mod
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import default_timeout

#: The one LOCAL wall time the rows are seeded at.
FROZEN_LOCAL = datetime(2026, 11, 14, 12, 0)

#: What counting a run's credits must not load.
_NOT_LOADED = ("kiro_crew.dashboard.handlers", "kiro_crew.dashboard.handlers.usage")

#: Freezes the clocks the credits read uses at ``FROZEN_LOCAL``, seeds a data home with
#: two rows of the run's chat and one of another chat, all stamped at that instant, sums
#: the run's credits over the hour before it, and prints the sum and which of
#: ``_NOT_LOADED`` loaded.
_CHILD = """
import json, sys
from pathlib import Path

import pytest

from kiro_crew import cli_chat_headless, usage_rows
from kiro_crew.testing.clock import ManualClock

clock = ManualClock(start=FROZEN_LOCAL.timestamp())
patches = pytest.MonkeyPatch()
clock.install(patches, cli_chat_headless, time=True)
clock.install(patches, usage_rows, time=True, datetime=True)

shard_dir = Path(sys.argv[1]) / "usage" / "tokens"
shard_dir.mkdir(parents=True)
stamp = FROZEN_LOCAL.astimezone().isoformat()
rows = [
    {"_type": "tokens", "ts": stamp, "slot": "chat-1-1", "credits": 1.5},
    {"_type": "tokens", "ts": stamp, "slot": "chat-1-1", "credits": 2.0},
    {"_type": "tokens", "ts": stamp, "slot": "chat-9-9", "credits": 40.0},
]
(shard_dir / f"{FROZEN_LOCAL:%Y-%m-%d}.jsonl").write_text(
    "".join(json.dumps(row) + "\\n" for row in rows), encoding="utf-8"
)
spent = cli_chat_headless.usage_credits({"chat-1-1"}, FROZEN_LOCAL.timestamp() - 3600)
print(json.dumps([[name for name in NOT_LOADED if name in sys.modules], spent]))
"""


def _child_code() -> str:
    """The child's source, with its two constants bound ahead of it."""
    head = "import datetime\n"
    head += f"NOT_LOADED = {_NOT_LOADED!r}\nFROZEN_LOCAL = {FROZEN_LOCAL!r}\n"
    return head + _CHILD


def test_a_headless_run_counts_its_credits_without_the_dashboard_handlers(tmp_path: Path) -> None:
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
    loaded, spent = json.loads(res.stdout.strip().splitlines()[-1])
    assert loaded == []
    assert spent == 3.5


def test_the_dashboards_read_of_one_session_keeps_the_facades_directory_and_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``usage.slot_turn_usage`` reads the facade's shard directory at the facade's clock.

    ``usage_rows`` holds a clock thirty days later and the data home holds no shard, so a
    read that took its window or its directory from that module returns no row.
    """
    ManualClock(start=FROZEN_LOCAL.timestamp()).install(
        monkeypatch, usage_mod, time=True, datetime=True
    )
    ManualClock(start=FROZEN_LOCAL.timestamp() + 30 * 86400).install(
        monkeypatch, usage_rows, time=True, datetime=True
    )
    shard_dir = tmp_path / "tokens"
    shard_dir.mkdir()
    monkeypatch.setattr(usage_mod, "_TOKEN_USAGE_DIR", shard_dir)
    stamp = FROZEN_LOCAL.astimezone().isoformat()
    record = {"_type": "tokens", "ts": stamp, "slot": "chat-1-1", "credits": 1.5}
    (shard_dir / f"{FROZEN_LOCAL:%Y-%m-%d}.jsonl").write_text(json.dumps(record) + "\n", "utf-8")

    assert [row["credits"] for row in usage_mod.slot_turn_usage("chat-1-1", 1)] == [1.5]


def test_a_window_with_an_end_is_measured_back_from_that_end_not_from_a_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``until`` ends the window, and the window starts ``days`` before ``until``.

    The facade's clock stands ten days after that end and ``usage_rows``' thirty, so a
    window measured back from either clock starts after the row inside the real one. The
    row stamped at the end itself is outside: the end is exclusive.
    """
    until = FROZEN_LOCAL.timestamp() + 3600
    ManualClock(start=until + 10 * 86400).install(monkeypatch, usage_mod, time=True, datetime=True)
    ManualClock(start=until + 30 * 86400).install(monkeypatch, usage_rows, time=True, datetime=True)
    shard_dir = tmp_path / "tokens"
    shard_dir.mkdir()
    monkeypatch.setattr(usage_mod, "_TOKEN_USAGE_DIR", shard_dir)
    records = [
        {"_type": "tokens", "ts": stamp, "slot": "chat-1-1", "credits": credits}
        for stamp, credits in (
            (FROZEN_LOCAL.astimezone().isoformat(), 1.5),
            (datetime.fromtimestamp(until).astimezone().isoformat(), 2.0),
        )
    ]
    (shard_dir / f"{FROZEN_LOCAL:%Y-%m-%d}.jsonl").write_text(
        "".join(json.dumps(record) + "\n" for record in records), "utf-8"
    )

    turns = usage_mod.slot_turn_usage("chat-1-1", 1, until=until)

    assert [row["credits"] for row in turns] == [1.5]
