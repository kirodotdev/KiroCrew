"""A Bot's Usage card parses each usage shard once, not every row on every open.

A repeat open with nothing new parses no row; after one new turn only today's shard,
the one that grew, is parsed again. The figures stay the same.
"""

import json
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

from member_goals_helpers import ORDINARY, _owner_ok, _quiet_sel, _seed  # noqa: F401
from test_member_goals_usage import DAY, _bind, _get, _row, _serve_fold, _state

from kiro_crew.acp.types import TurnUsage
from kiro_crew.dashboard.handlers import member_usage, usage

PER_DAY, OWN_EVERY = 200, 100  # 6,000 rows over 30 days, 1% of them the Bot's


class Parses:
    """Counts the ``tokens`` rows ``json.loads`` parses."""

    def __init__(self):
        self.rows, self._real = 0, json.loads

    def loads(self, *a, **k):
        value = self._real(*a, **k)
        if isinstance(value, dict) and value.get("_type") == "tokens":
            self.rows += 1
        return value

    def take(self):
        rows, self.rows = self.rows, 0
        return rows


def _seed_days(slot, now):
    midnight = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
    step = (datetime.fromtimestamp(now) - midnight) / (PER_DAY + 1)
    for back in range(30):
        start = midnight - timedelta(days=back)
        lines = []
        for n in range(PER_DAY):
            key = slot if n % OWN_EVERY == 0 else f"chat-{n % 40}-other"
            record = usage._build_token_record(
                key,
                "test-model",
                TurnUsage(credits=1.0),
                "acp",
                (start + step * (n + 1)).astimezone(),
                surface="dashboard",
            )
            lines.append(json.dumps(record) + "\n")
        path = usage._shard_path_for(start + timedelta(hours=12))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(lines), encoding="utf-8")


def test_a_repeat_open_parses_only_the_shard_that_grew(_floor_monkeypatch):
    now = time.time()
    _floor_monkeypatch.setattr(member_usage, "time", SimpleNamespace(time=lambda: now))
    _seed()
    slug, slot = _bind(ORDINARY, now - 60 * DAY)
    _serve_fold(_floor_monkeypatch, _state(slot))
    _seed_days(slot, now)
    parses = Parses()
    _floor_monkeypatch.setattr(json, "loads", parses.loads)

    status, _text, cold = _get(slug, 30)
    first = parses.take()
    status_again, _text, warm = _get(slug, 30)
    repeat = parses.take()
    _row(slot, now, credits=1.0)
    parses.take()
    status_after, _text, grown = _get(slug, 30)
    after_one_turn = parses.take()

    assert (status, status_again, status_after) == (200, 200, 200)
    # How many of the oldest day's rows fall inside the period depends on the local
    # clock (a DST change moves the cutoff), so the figures are compared, not pinned.
    assert cold["usage"]["status"] == "reported" and cold["usage"]["credits"] >= 58
    assert warm["usage"] == cold["usage"]
    assert grown["usage"]["credits"] == cold["usage"]["credits"] + 1
    assert (first, repeat, after_one_turn) == (6000, 0, 201), (first, repeat, after_one_turn)
