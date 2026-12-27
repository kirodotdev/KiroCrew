"""The cold-start replay merged with a live window holds only the rows that decide it.

The paged read must give the replay the full read gives: same merge by delivery
identity, same order (by timestamp only when every row has one), same ``/clear``
cut, and the same quotas with the notices a rotation posted left out.
"""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from kiro_crew import context, history_cache
from kiro_crew.clear_command import is_clear_command_row
from kiro_crew.context_assembly import replay as _replay
from kiro_crew.history import ConversationLog
from kiro_crew.session_compaction_methods import ROTATION_NOTICE_META_KEY
from kiro_crew.warm_task_brief_contract import WARM_TASK_BRIEF_KINDS

KEY = "dashboard:live"
NOTICE_META = {"kind": "compaction", ROTATION_NOTICE_META_KEY: "soft"}


def _replay_of(disk, pending, current, excluded, *, conv_max, inject_max):
    """The replay's merge, filters, ``/clear`` cut and quotas over *disk* (oldest first)."""
    rows = _replay._merge_replay_rows(disk, pending, current, excluded)
    rows = context._without_warm_task_brief_messages(rows)
    rows = [r for r in rows if not _replay.is_context_cap_notice(r)]
    for i in range(len(rows) - 1, -1, -1):
        if is_clear_command_row(rows[i]):
            rows = rows[i + 1 :]
            break
    return _replay._quota_tail(
        rows,
        conv_max=conv_max,
        inject_max=inject_max,
        skip_rotation_notices=True,
    )


def _row(rng: random.Random, i: int, untimed: bool) -> dict:
    role = rng.choice(("user", "user", "assistant", "assistant", "inject", "tool", "nudge"))
    content = "/clear now" if role == "user" and rng.random() < 0.06 else f"row {i}"
    row: dict = {"role": role, "content": content}
    minute = max(0, i + (rng.randint(-30, 30) if rng.random() < 0.15 else 0))
    stamp = f"2026-11-{1 + minute // 1440:02d}T{minute // 60 % 24:02d}:{minute % 60:02d}:00"
    if not (untimed and rng.random() < 0.05):
        row["ts"] = stamp if rng.random() < 0.1 else stamp + "+00:00"
    meta: dict = {}
    if rng.random() < 0.5:
        meta["mid"] = f"m{i}"
    pick = rng.random()
    if pick < 0.05:
        meta["kind"] = sorted(WARM_TASK_BRIEF_KINDS)[0]
    elif pick < 0.08:
        meta["notice"] = _replay.CONTEXT_CAP_NOTICE
    elif pick < 0.14 and role == "user":
        meta.update(steer=True, steerState="retracted")
    elif pick < 0.3 and role == "assistant":
        meta.update(NOTICE_META)
    if meta:
        row["meta"] = meta
    return row


def _case(rng: random.Random):
    """Disk rows (oldest first) and a live window over them."""
    untimed = rng.random() < 0.3
    disk = [_row(rng, i, untimed) for i in range(rng.randint(0, 120))]
    for _ in range(rng.randint(0, 3) if disk else 0):
        # A row written twice: the merge replaces the oldest copy first.
        disk.insert(rng.randrange(len(disk) + 1), dict(rng.choice(disk)))
    if disk and rng.random() < 0.6:
        # A /clear among the newest rows, so the cut lands inside the quotas.
        at = max(0, len(disk) - rng.randint(1, 12))
        clear = {"role": "user", "content": "/clear"}
        if "ts" in disk[at]:
            clear["ts"] = disk[at]["ts"]
        disk.insert(at, clear)
    # The live window: copies of the newest disk rows (some twice), plus new rows.
    tail = [dict(r) for r in disk[-rng.randint(0, 25) :]] if disk else []
    tail += [dict(r) for r in rng.sample(disk, min(len(disk), 3))]
    tail += [_row(rng, 1000 + j, untimed) for j in range(rng.randint(0, 6))]
    pending = sorted(tail, key=lambda r: r.get("ts") or "") if rng.random() < 0.5 else tail
    current = rng.choice([None, *pending[-2:]]) if pending else None
    excluded = rng.sample(pending, min(len(pending), rng.randint(0, 2)))
    return disk, pending, current, excluded


def _write(tmp_path: Path, disk: list[dict]) -> ConversationLog:
    log = ConversationLog(base_dir=tmp_path)
    path = log._path(KEY)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in disk), encoding="utf-8")
    return log


@pytest.mark.parametrize("seed", range(300))
def test_the_held_rows_give_the_replay_of_every_row(seed: int) -> None:
    disk, pending, current, excluded = _case(random.Random(seed))
    live = [*pending, *([current] if current is not None else []), *excluded]
    quotas = {"conv_max": 6, "inject_max": 2}
    held = _replay._merge_candidates(disk, live, **quotas)
    want = _replay_of(disk, pending, current, excluded, **quotas)
    assert _replay_of(held, pending, current, excluded, **quotas) == want
    assert all(r["role"] in _replay.REPLAY_ROLES for r in held if r.get("ts"))
    # A rotated chat is read from its end, and holds no more.
    back = _replay._merge_candidates(iter(disk[::-1]), live, newest_first=True, **quotas)
    assert _replay_of(back, pending, current, excluded, **quotas) == want
    assert len(back) <= len(held) + 1


@pytest.mark.parametrize("seed", range(40))
def test_the_paged_live_window_replay_matches_the_full_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    disk, pending, current, excluded = _case(random.Random(seed))
    log = _write(tmp_path, disk)
    want = _replay_of(
        log.read_messages_chained(KEY),
        pending,
        current,
        excluded,
        conv_max=_replay._REPLAY_CONVERSATION_MAX_ROWS,
        inject_max=_replay._REPLAY_INJECT_MAX_ROWS,
    )
    monkeypatch.setattr(history_cache, "_TRANSCRIPT_CACHE_MAX_BYTES", 1)
    log._msg_cache.clear()
    kwargs = dict(pending_messages=pending, current_message=current, exclude_messages=excluded)
    assert context._replay_rows(log, KEY, **kwargs) == want


@pytest.mark.parametrize(
    ("case", "want"),
    [
        ("timed", ["row 28", "row 29", "live"]),
        # A row with no timestamp keeps the rows in file order.
        ("untimed", ["row 28", "row 29", "live"]),
        # An older row's /clear stamped later is the newest clear once rows sort.
        ("late_clear", ["row 29", "live"]),
    ],
)
def test_the_replay_starts_after_a_clear_the_live_window_does_not_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str, want: list[str]
) -> None:
    monkeypatch.setattr(history_cache, "_TRANSCRIPT_CACHE_MAX_BYTES", 1)
    disk = [
        {"role": "user", "content": f"row {i}", "ts": f"2026-11-01T00:{i:02d}:00Z"}
        for i in range(30)
    ]
    disk[27]["content"] = "/clear"
    if case == "untimed":
        del disk[27]["ts"], disk[29]["ts"]
    if case == "late_clear":
        disk[10].update(content="/clear", ts="2026-11-01T00:28:30Z")
    log = _write(tmp_path, disk)
    new = {"role": "assistant", "content": "live", "ts": "2026-11-01T01:00:00Z"}
    rows = context._replay_rows(log, KEY, pending_messages=[new])
    assert [r["content"] for r in rows] == want


def test_only_the_newest_rows_are_held() -> None:
    disk = [
        {"role": "user", "content": f"row {i}", "ts": f"2026-11-01T{i // 60:02d}:{i % 60:02d}:00Z"}
        for i in range(600)
    ]
    held = _replay._merge_candidates(disk, [], conv_max=6, inject_max=2)
    assert held == disk[-6:]
    assert (
        _replay._merge_candidates(disk[::-1], [], conv_max=6, inject_max=2, newest_first=True)
        == held
    )


@pytest.mark.parametrize("live", [True, False], ids=["merged", "disk_only"])
def test_rotation_notices_take_no_conversation_slot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, live: bool
) -> None:
    # A tab that rotated after every reply. The replay leaves each notice out, so
    # no notice may take a conversation row's place: not among the rows held for
    # a merge with a live snapshot, not in the quotas after it, and not in a read
    # of the disk alone.
    monkeypatch.setattr(history_cache, "_TRANSCRIPT_CACHE_MAX_BYTES", 1)
    disk = []
    for i in range(400):
        stamp = f"2026-11-01T{i // 60:02d}:{i % 60:02d}"
        disk += [
            {"role": "user", "content": f"q{i}", "ts": f"{stamp}:00Z"},
            {"role": "assistant", "content": f"a{i}", "ts": f"{stamp}:10Z"},
            {"role": "assistant", "content": "rotated", "ts": f"{stamp}:20Z", "meta": NOTICE_META},
        ]
    log = _write(tmp_path, disk)
    current = {"role": "user", "content": "next", "ts": "2026-11-02T00:00:00Z"}
    snapshot = {"current_message": current} if live else {}
    rows = context._replay_rows(log, KEY, **snapshot)
    assert len(rows) == _replay._REPLAY_CONVERSATION_MAX_ROWS
    assert rows[-1]["content"] == "a399"
