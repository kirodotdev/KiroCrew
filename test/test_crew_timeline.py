"""Crew Mode timeline: every bar comes from a recorded transcript row.

``crew_timeline.derive_lane`` is pure, so each case feeds synthetic rows shaped like
the ones the chat transcript writes (role, content, ts, meta) and checks the bars,
marks and hand-offs; the route test drives ``api_crew_timeline`` with stub slots.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew import crew_mode, crew_timeline
from kiro_crew.testing.synthetic_credentials import github_classic

T0 = datetime(2026, 10, 21, 3, 0, 0, tzinfo=timezone.utc)


def _yielding(serialize):
    """The state's ``serialize_slots_yielding`` over a stub's synchronous rows."""

    async def serialize_slots_yielding(**kwargs):
        return serialize(**kwargs)

    return serialize_slots_yielding


def _at(seconds: float) -> str:
    return (T0 + timedelta(seconds=seconds)).isoformat()


def _row(role: str, seconds: float, content: str = "", **meta: Any) -> dict[str, Any]:
    row: dict[str, Any] = {"role": role, "content": content, "ts": _at(seconds)}
    if meta:
        row["meta"] = meta
    return row


def _send(seconds: float, target: str, tcid: str) -> dict[str, Any]:
    payload = {"tool_id": "kirocrew-dashboard::session_send", "arguments": {"target": target}}
    return _row(
        "tool",
        seconds,
        "🔧 @kirocrew-dashboard/session_send",
        tool_call_id=tcid,
        input=json.dumps(payload),
    )


def _lane(rows: list[dict[str, Any]], *, now: float = 100, running=False, waiting=False):
    return crew_timeline.derive_lane(
        rows, now=T0 + timedelta(seconds=now), running=running, waiting_now=waiting
    )


def _kinds(lane: dict[str, Any]) -> list[str]:
    return [bar["kind"] for bar in lane["segments"]]


def test_a_finished_turn_is_one_bar_from_its_recorded_elapsed_time():
    lane = _lane(
        [
            _row("user", 0, "go"),
            _row("assistant", 10, "done", turn_stats={"elapsed_ms": 8000, "credits": 0.5}),
        ]
    )
    (turn,) = lane["segments"]
    assert turn["kind"] == "turn"
    assert turn["start"] == _at(2) and turn["end"] == _at(10)
    assert turn["end_bound"] == "recorded"
    assert lane["credits"] == 0.5


def test_a_turn_stopped_after_its_narration_runs_from_the_row_that_opened_it():
    # A Stop during a long tool call puts the whole turn's time on the narration
    # written at one second: the bar is the turn's real interval, not one that
    # ends at the narration and starts before the person sent anything.
    lane = _lane(
        [
            _row("user", 0, "go"),
            _row("assistant", 1, "looking", turn_stats={"elapsed_ms": 120_000}),
        ],
        now=200,
    )
    (turn,) = [bar for bar in lane["segments"] if bar["kind"] == "turn"]
    assert (turn["start"], turn["end"]) == (_at(0), _at(120))


def test_a_finished_timeline_ends_where_a_stopped_turn_ended_not_at_the_stop_row():
    # Stop pressed at 100s, the turn acknowledges it at 105s: the header's end is
    # the recorded turn end, the same moment the turn bar ends.
    lane = _lane(
        [
            _row("user", 0, "go"),
            _row("assistant", 1, "looking", turn_stats={"elapsed_ms": 105_000}),
            _row("system", 100, "stopped"),
        ],
        now=200,
    )
    head = crew_timeline.summarize([lane], now=T0 + timedelta(seconds=200), live=False)
    assert head["ended"] == _at(105) and head["elapsed_ms"] == 105_000


@pytest.mark.parametrize(
    "steer",
    [
        _row("user", 50, "use main", steer=True, steerState="written", human=True),
        _row("user", 50, "", steer=True, steerState="retracted", human=True),
    ],
    ids=["written", "retracted"],
)
def test_a_steer_row_left_from_a_stopped_turn_never_opens_the_next_one(steer):
    # The chat writes a steer as a ``user`` row with ``meta.steer``. Turn 1: opened
    # at 0s, narration at 1s, a steer at 50s, stopped at 120s. Turn 2 opens at
    # 1800s and is still running at 1860s.
    lane = _lane(
        [
            _row("user", 0, "go"),
            _row("assistant", 1, "looking", turn_stats={"elapsed_ms": 120_000}),
            steer,
            _row("user", 1800, "again"),
        ],
        now=1860,
        running=True,
    )
    turns = [bar for bar in lane["segments"] if bar["kind"] == "turn"]
    assert [(bar["start"], bar["end"]) for bar in turns] == [
        (_at(0), _at(120)),
        (_at(1800), _at(1860)),
    ]


def _turn_bars(lane: dict[str, Any]) -> list[tuple[str, str, str]]:
    return [
        (bar["start"], bar["end"], bar["end_bound"])
        for bar in lane["segments"]
        if bar["kind"] == "turn"
    ]


@pytest.mark.parametrize(
    "opener",
    [
        _row("nudge", 600, "patrol: check the ledger", nudge={"loop_id": "l1"}),
        _row("subagent", 600, "sub-agent finished"),
        _row("inject", 600, "nightly run", injectKind="cron", cronLabel="nightly"),
        _row("inject", 600, "workflow step", injectKind="workflow"),
        _row("inject", 600, "app message", injectKind="mcp_app"),
        _row("inject", 600, "a job finished", injectKind="automation_notice"),
    ],
    ids=["nudge", "subagent", "inject-cron", "inject-workflow", "inject-app", "inject-notice"],
)
def test_a_running_turn_opened_by_a_wake_runs_from_that_row(opener):
    # A wake, a sub-agent's completion or a dispatched inject opens a turn the way
    # a person's message does: one finished turn (0..10s), then a wake at 600s
    # whose turn still runs at 660s.
    lane = _lane(
        [
            _row("user", 0, "go"),
            _row("assistant", 10, "done", turn_stats={"elapsed_ms": 10_000}),
            opener,
        ],
        now=660,
        running=True,
    )
    assert _turn_bars(lane) == [(_at(0), _at(10), "recorded"), (_at(600), _at(660), "now")]


def test_a_wake_opened_turn_stopped_after_its_narration_starts_at_the_wake():
    lane = _lane(
        [
            _row("nudge", 600, "wake"),
            _row("assistant", 601, "looking", turn_stats={"elapsed_ms": 120_000}),
        ],
        now=1000,
    )
    assert _turn_bars(lane) == [(_at(600), _at(720), "recorded")]


def test_a_turn_that_left_no_reply_does_not_stretch_the_next_running_turn():
    # A conductor turn at 0s ends on its tool calls (no reply row, so no stats);
    # the session idles 30 minutes; the person's message at 1800s runs until now.
    # The no-reply turn still draws no turn bar of its own.
    lane = _lane(
        [
            _row("user", 0, "dispatch the fix"),
            _row("tool", 5, "🔧 @kirocrew-work/work_dispatch", tool_call_id="d"),
            _row("tool", 8, "🔧 @kirocrew-core/autonudge_stop", tool_call_id="s"),
            _row("user", 1800, "status?"),
        ],
        now=1860,
        running=True,
    )
    assert _turn_bars(lane) == [(_at(1800), _at(1860), "now")]


@pytest.mark.parametrize(
    "inside",
    [
        _row("inject", 30, "resume", injectKind="recovery"),
        _row("inject", 30, "a note"),
        _row("user", 30, "use main", steer=True, steerState="consumed", human=True),
        _row("nudge", 30, "check CI", steer=True, steerState="consumed"),
    ],
    ids=["recovery-inject", "note-inject", "person-steer", "automation-steer"],
)
def test_a_row_that_continues_a_running_turn_keeps_its_start(inside):
    lane = _lane([_row("user", 0, "go"), inside], now=90, running=True)
    assert _turn_bars(lane) == [(_at(0), _at(90), "now")]


def _waiting_send(seconds: float) -> dict[str, Any]:
    return _row("user", seconds, "also this", queuedEntryId="q1", human=True)


@pytest.mark.parametrize(
    "rows, want",
    [
        # The turn above the waiting send still ends with its own stats.
        (
            [
                _row("user", 0, "go"),
                _waiting_send(10),
                _row("assistant", 30, "done", turn_stats={"elapsed_ms": 30_000}),
            ],
            [(0, 30)],
        ),
        # The window starts after the turn's opener: the send still opens nothing.
        (
            [_waiting_send(10), _row("assistant", 30, "done", turn_stats={"elapsed_ms": 30_000})],
            [(0, 30)],
        ),
        # A Stop put the turn's 20s on the narration before the send's row.
        (
            [
                _row("user", 0, "go"),
                _row("assistant", 1, "looking", turn_stats={"elapsed_ms": 20_000}),
                _waiting_send(10),
            ],
            [(0, 20)],
        ),
    ],
    ids=["finished", "window-starts-mid-turn", "stopped-turn"],
)
def test_a_bot_chats_waiting_send_written_mid_turn_opens_no_turn(rows, want):
    # A Bot conversation writes a waiting send's row where the person sent it,
    # inside the running turn, so it neither cuts that turn nor starts one there.
    lane = _lane(rows, now=60, running=True)
    assert _turn_bars(lane) == [(_at(start), _at(end), "recorded") for start, end in want]


def test_the_waiting_send_key_is_the_one_the_bot_chat_writes():
    from kiro_crew.dashboard.responsive_chat import QUEUED_ROW_META_KEY

    assert crew_timeline._QUEUED_ROW_KEY == QUEUED_ROW_META_KEY


def test_the_opener_roles_are_the_ones_the_chat_groups_turns_by():
    from kiro_crew.dashboard.chat_handlers import _TURN_OPENER_ROLES

    assert crew_timeline._TURN_OPENER_ROLES == _TURN_OPENER_ROLES


@pytest.mark.parametrize(
    "ended",
    [
        _row("error", 10, "backend went away"),
        _row("assistant", 10, "done", turn_stats={"elapsed_ms": 10_000}),
    ],
    ids=["after-error", "after-reply"],
)
@pytest.mark.parametrize("kind", ["recovery", "user_replay"])
def test_a_resume_after_the_turn_ended_runs_from_the_resume(ended, kind):
    # The turn ended at 10s; a Resume at 600s dispatches a run that still goes at 660s.
    lane = _lane(
        [_row("user", 0, "go"), ended, _row("inject", 600, "resume", injectKind=kind)],
        now=660,
        running=True,
    )
    assert _turn_bars(lane)[-1] == (_at(600), _at(660), "now")


def test_an_assistant_row_without_turn_stats_draws_no_turn():
    lane = _lane([_row("user", 0, "go"), _row("assistant", 5, "partial")])
    assert lane["segments"] == []


def test_a_running_turn_runs_to_now_and_says_so():
    lane = _lane([_row("user", 10, "go")], now=40, running=True)
    (turn,) = lane["segments"]
    assert (turn["start"], turn["end"], turn["end_bound"]) == (_at(10), _at(40), "now")


def test_an_idle_session_has_no_open_bar():
    assert _lane([_row("user", 10, "go")], running=False)["segments"] == []


def test_a_tool_ends_at_the_next_row_because_its_finish_is_not_stamped():
    lane = _lane(
        [
            _row("tool", 1, "🔧 @kirocrew-work/work_brief", tool_call_id="a", done=True),
            _row("assistant", 4, "next"),
        ]
    )
    (tool,) = lane["segments"]
    assert tool["kind"] == "tool"
    assert (tool["start"], tool["end"], tool["end_bound"]) == (_at(1), _at(4), "next_row")
    assert tool["label"] == "@kirocrew-work/work_brief"


def test_a_tool_with_no_later_row_in_an_idle_session_is_a_point_not_a_guess():
    lane = _lane([_row("tool", 1, "🔧 @x/y", tool_call_id="a", done=True)])
    (tool,) = lane["segments"]
    assert tool["start"] == tool["end"] == _at(1)


def test_an_approval_wait_is_the_recorded_gap_between_the_call_and_its_approval():
    lane = _lane(
        [
            _row("tool", 2, "🔧 @kirocrew-dashboard/session_send", tool_call_id="s"),
            _row("tool", 12, "✅ @kirocrew-dashboard/session_send", tool_call_id="s"),
            _row("tool", 13, "🔧 @x/other", tool_call_id="o"),
        ]
    )
    waiting, tool, other = lane["segments"]
    assert waiting["kind"] == "waiting" and waiting["end_bound"] == "recorded"
    assert (waiting["start"], waiting["end"]) == (_at(2), _at(12))
    assert tool["kind"] == "tool" and (tool["start"], tool["end"]) == (_at(12), _at(13))
    assert other["label"] == "@x/other"
    # The ✅ row is the same call, not a second tool.
    assert _kinds(lane).count("tool") == 2


def test_a_pending_question_is_waiting_until_now():
    lane = _lane(
        [_row("tool", 5, "🔧 @kirocrew-core/ask_question", tool_call_id="q")],
        now=30,
        running=True,
        waiting=True,
    )
    bars = {bar["kind"]: bar for bar in lane["segments"]}
    assert bars["waiting"]["end"] == _at(30) and bars["waiting"]["end_bound"] == "now"


def test_a_permission_row_waits_until_the_next_row():
    lane = _lane([_row("permission", 3, "Run ls"), _row("tool", 9, "✅ Run ls")])
    assert lane["segments"][0]["kind"] == "waiting"
    assert lane["segments"][0]["end"] == _at(9)


def test_error_rows_and_refusals_are_marks_not_bars():
    lane = _lane(
        [
            _row("error", 3, "MCP readiness timed out", kind="session_start_failed"),
            _row("tool", 4, "🚫 Run rm (rejected)", tool_call_id="r"),
            _row("system", 5, "❌ Compaction failed."),
        ]
    )
    assert lane["segments"] == []
    assert [m["kind"] for m in lane["marks"]] == ["failed", "refused", "failed"]


def test_an_error_ends_the_open_turn():
    lane = _lane([_row("user", 0, "go"), _row("error", 2, "boom")], now=9, running=True)
    assert lane["segments"] == []


def test_rows_without_a_timestamp_are_skipped():
    lane = _lane([{"role": "user", "content": "x"}, {"role": "user", "ts": "nope"}])
    assert lane["first_ts"] == "" and lane["segments"] == []


def test_a_handoff_joins_the_senders_call_to_the_workers_seed_row():
    root = {
        "key": "root",
        **_lane(
            [
                _row("tool", 2, "🔧 @kirocrew-dashboard/session_create", tool_call_id="c"),
                _send(5, "w1", "s"),
                _send(5.5, "w2", "u"),
                _send(9, "w1", "t"),
            ]
        ),
    }
    worker = {
        "key": "w1",
        **_lane([_row("user", 6, "[sent by session root via session_send]\n\nWrite it")]),
    }
    # w2's seed lands after root's send to w1 at 5.5 and 9; only its own send pairs.
    second = {
        "key": "w2",
        **_lane([_row("user", 5.7, "[sent by session root via session_send]\n\nhi")]),
    }
    stray = {
        "key": "w3",
        **_lane([_row("user", 7, "[sent by session nobody via session_send]\n\nhi")]),
    }
    links = crew_timeline.handoffs([root, worker, second, stray])
    assert links == [
        {"from": "root", "to": "w1", "start": _at(5), "end": _at(6)},
        {"from": "root", "to": "w2", "start": _at(5.5), "end": _at(5.7)},
    ]


def test_only_the_genuine_envelope_on_an_unmarked_row_is_a_seed():
    """G3: the quoted (defanged) form and a person typing the envelope are no hand-off."""
    from kiro_crew.history import HUMAN_TURN_META_KEY

    assert crew_timeline._HUMAN_TURN_KEY == HUMAN_TURN_META_KEY
    genuine = "[sent by session root via session_send]\n\nWrite it"
    rows = [
        _row("user", 1, "[quoted: sent by session root via session_send]\n\nhi"),
        _row("user", 2, genuine, human=True),
        _row("user", 3, genuine),
    ]
    assert [seed["ts"] for seed in _lane(rows)["seeds"]] == [_at(3)]


def test_a_send_without_a_readable_target_is_no_handoff():
    assert crew_timeline.send_target({"meta": {"input": "not json"}}) == ""
    assert crew_timeline.send_target({"meta": {"input": '{"target": "w9"}'}}) == "w9"


def test_the_header_is_real_elapsed_time_and_summed_credits():
    lanes = [
        {"first_ts": _at(0), "last_ts": _at(30), "credits": 0.25},
        {"first_ts": _at(5), "last_ts": _at(50), "credits": 0.5},
    ]
    done = crew_timeline.summarize(lanes, now=T0 + timedelta(seconds=99), live=False)
    assert done["elapsed_ms"] == 50_000 and done["credits"] == 0.75
    live = crew_timeline.summarize(lanes, now=T0 + timedelta(seconds=99), live=True)
    assert live["elapsed_ms"] == 99_000


def _billed(monkeypatch, by_slot: dict[str, list[float]]) -> list[tuple[str, float, Any]]:
    """Stub the per-turn usage store: *by_slot*'s credits, one row each; returns the reads."""
    from kiro_crew.dashboard.handlers import usage

    reads: list[tuple[str, float, Any]] = []

    def slot_turn_usage(slot: str, days: float, *, until: Any = None) -> list[dict[str, Any]]:
        reads.append((slot, days, until))
        return [{"credits": value} for value in by_slot.get(slot, [])]

    monkeypatch.setattr(usage, "slot_turn_usage", slot_turn_usage)
    return reads


def test_a_turn_that_left_no_reply_still_counts_its_billed_credits(monkeypatch):
    # The conductor's second turn ends on autonudge_stop: no reply row, no turn_stats.
    rows = [
        _row("user", 0, "go"),
        _row("assistant", 10, "done", turn_stats={"elapsed_ms": 8000, "credits": 0.5}),
        _row("user", 20, "[auto-nudge cycle 1]"),
        _row("tool", 22, "🔧 @kirocrew-dashboard/autonudge_stop", tool_call_id="stop"),
    ]
    lane = {"key": "root", **_lane(rows)}
    assert lane["credits"] == 0.5
    reads = _billed(monkeypatch, {"root": [0.5, 0.25]})
    now = T0 + timedelta(days=1)
    crew_timeline.add_billed_credits([lane], now=now)
    assert lane["credits"] == 0.75
    # The store is read for the lane's own slot from its first loaded row on, and
    # the window ends at the caller's clock, not a later one taken at read time.
    assert reads == [("root", pytest.approx(1.0), now.timestamp())]


def test_a_lane_the_store_has_nothing_for_keeps_its_recorded_credits(monkeypatch):
    lanes = [
        {"key": "w1", "first_ts": _at(0), "credits": 0.3},
        {"key": "empty", "first_ts": "", "credits": 0.0},
    ]
    reads = _billed(monkeypatch, {})
    crew_timeline.add_billed_credits(lanes, now=T0 + timedelta(seconds=60))
    assert [lane["credits"] for lane in lanes] == [0.3, 0.0]
    # A lane with no timed row has no window to read.
    assert [slot for slot, _days, _until in reads] == ["w1"]


def test_a_finished_timeline_with_no_timed_row_has_no_end():
    # A finished header with no recorded moment has no end; it never takes the request's clock.
    lane = _lane([{"role": "user", "content": "go"}])
    head = crew_timeline.summarize([lane], now=T0 + timedelta(seconds=99), live=False)
    assert head["ended"] == "" and head["elapsed_ms"] == 0


def test_a_long_lane_keeps_its_newest_bars_and_counts_the_rest(monkeypatch):
    monkeypatch.setattr(crew_timeline, "MAX_SEGMENTS_PER_LANE", 2)
    rows = [_row("tool", i, f"🔧 @x/t{i}", tool_call_id=str(i)) for i in range(4)]
    lane = _lane(rows)
    assert lane["dropped_segments"] == 2
    assert [bar["label"] for bar in lane["segments"]] == ["@x/t2", "@x/t3"]


def test_a_long_window_is_one_pass_not_a_scan_per_tool_row(monkeypatch):
    """G2: 10,000 rows of auto-approved calls (no ✅ rows) cost work linear in the rows.

    Counted, not timed: every row read goes through ``_meta`` and ``_content``, so a
    scan to the end per tool row (the old shape) reads ~25 million rows here.
    """
    reads = {"n": 0}
    real_meta, real_content = crew_timeline._meta, crew_timeline._content

    def _meta(row):
        reads["n"] += 1
        return real_meta(row)

    def _content(row):
        reads["n"] += 1
        return real_content(row)

    monkeypatch.setattr(crew_timeline, "_meta", _meta)
    monkeypatch.setattr(crew_timeline, "_content", _content)
    rows = []
    for i in range(5000):
        rows.append(_row("tool", i * 2, f"🔧 @x/t{i}", tool_call_id=f"c{i}", done=True))
        rows.append(_row("assistant", i * 2 + 1, "ok"))
    lane = _lane(rows, now=20_000)
    assert reads["n"] < 20 * len(rows)
    assert lane["dropped_segments"] == 5000 - crew_timeline.MAX_SEGMENTS_PER_LANE


def test_an_approval_far_down_the_window_is_still_found():
    rows = [_row("tool", 0, "🔧 @x/run", tool_call_id="far")]
    rows += [_row("assistant", 1 + i, "noise") for i in range(50)]
    rows.append(_row("tool", 100, "✅ @x/run", tool_call_id="far"))
    waiting = [bar for bar in _lane(rows)["segments"] if bar["kind"] == "waiting"]
    assert waiting and waiting[0]["end"] == _at(100)


def test_labels_go_through_the_redactor():
    lane = {"segments": [{"label": "secret A"}], "marks": [{"label": "secret B"}, {"label": ""}]}
    crew_timeline.redact_labels(lane, lambda text: text.replace("secret", "[x]"))
    assert lane["segments"][0]["label"] == "[x] A"
    assert [m["label"] for m in lane["marks"]] == ["[x] B", ""]


def test_every_gap_is_named():
    assert set(crew_timeline.GAPS) >= {
        "thinking_vs_output",
        "tool_end_time",
        "tool_failure_status",
        "tokens",
        "closed_worker_rows",
        "rows_before_window",
        "served_model_unreported",
    }


# ── the route ────────────────────────────────────────────────────────────────


def _slot_row(key: str, **extra: Any) -> dict[str, Any]:
    return {"key": key, "title": key, "agent": "kirocrew", "messages": 1, **extra}


@pytest.fixture
def _route(monkeypatch):
    from kiro_crew.dashboard.handlers import crew_workers

    async def _allow(*_a: Any, **_k: Any) -> None:
        return None

    async def _loaded(slot: Any) -> None:
        return None

    monkeypatch.setattr(crew_workers, "_deny_app_caller", _allow)
    monkeypatch.setattr(crew_workers, "require_owner_dashboard_request", _allow)
    monkeypatch.setattr(crew_workers, "_closed_workers", lambda root, live: ["gone"])
    # The route's own loader, not the shared state facade: a patch there would be
    # bound by any facade that is first imported while it is in place.
    monkeypatch.setattr(crew_workers, "_load_window", _loaded)
    return crew_workers


def _state(
    rows: list[dict[str, Any]], windows: dict[str, list[dict[str, Any]]], log: Any = None
) -> Any:
    def serialize_slots(**_k: Any) -> list[dict[str, Any]]:
        out = [dict(r) for r in rows]
        crew_mode.stamp_rows(out)
        return out

    slots = {key: SimpleNamespace(key=key, messages=msgs) for key, msgs in windows.items()}
    return SimpleNamespace(
        serialize_slots=serialize_slots,
        serialize_slots_yielding=_yielding(serialize_slots),
        get_slot=slots.get,
        conversation_log=log,
    )


class _SavedLog:
    """A conversation log holding a closed worker's saved metadata and rows."""

    def __init__(self, meta: dict[str, Any], rows: list[dict[str, Any]] | Exception) -> None:
        self.meta, self.rows, self.tail_reads = meta, rows, []

    def get_metadata(self, key: str) -> dict[str, Any]:
        return self.meta if key == "dashboard:gone" else {}

    def read_messages_chained_tail(self, key: str, limit: int) -> list[dict[str, Any]]:
        self.tail_reads.append((key, limit))
        if isinstance(self.rows, Exception):
            raise self.rows
        return self.rows if key == "dashboard:gone" else []


def _get(state: Any, slot: str) -> Any:
    app = web.Application()
    app["state"] = state
    return make_mocked_request(
        "GET", f"/api/chat/slots/{slot}/crew-timeline", app=app, match_info={"slot": slot}
    )


@pytest.mark.asyncio
async def test_the_route_draws_the_root_then_its_workers_then_closed_ones(_route):
    rows = [
        _slot_row("root", agent="kirocrew-conductor", model="claude-x"),
        _slot_row("w1", created_by="root", served_model="claude-y"),
        _slot_row("other"),
    ]
    windows = {
        "root": [
            _row("user", 0, "go"),
            _send(1, "w1", "s"),
            _row("assistant", 4, "ok", turn_stats={"elapsed_ms": 4000, "credits": 0.2}),
        ],
        "w1": [
            _row("user", 2, "[sent by session root via session_send]\n\nhi"),
            _row("assistant", 6, "ok", turn_stats={"elapsed_ms": 4000, "credits": 0.3}),
        ],
    }
    resp = await _route.api_crew_timeline(_get(_state(rows, windows), "root"))
    body = json.loads(resp.text)
    assert [lane["key"] for lane in body["lanes"]] == ["root", "w1", "gone"]
    assert [lane["role"] for lane in body["lanes"]] == ["conductor", "worker", "worker"]
    assert (body["lanes"][0]["model"], body["lanes"][0]["model_source"]) == ("claude-x", "chosen")
    assert (body["lanes"][1]["model"], body["lanes"][1]["model_source"]) == ("claude-y", "served")
    assert body["lanes"][2]["status"] == "closed" and body["lanes"][2]["segments"] == []
    # No conversation log to read: the closed lane has no record and says so.
    assert body["lanes"][2]["record"] is False and body["lanes"][2]["title"] == "gone"
    assert "closed_worker_rows" in body["gaps"]
    assert body["handoffs"] == [{"from": "root", "to": "w1", "start": _at(1), "end": _at(2)}]
    # The raw tool arguments the hand-offs were paired from never leave the gateway.
    assert all("sends" not in lane and "seeds" not in lane for lane in body["lanes"])
    assert body["credits"] == 0.5 and body["live"] is False
    assert body["elapsed_ms"] == 6000
    assert "tool_end_time" in body["gaps"]
    # The closed lane runs on the default, so the served-model gap is named.
    assert "served_model_unreported" in body["gaps"]
    assert "other" not in {lane["key"] for lane in body["lanes"]}


@pytest.mark.asyncio
async def test_a_lane_groups_an_interrupted_worker_as_the_workers_list_does(_route, monkeypatch):
    monkeypatch.setattr(_route, "_looping", lambda key: False)
    rows = [
        _slot_row("root", agent="kirocrew-conductor", interrupted=True),
        _slot_row("w1", created_by="root", interrupted=True),
        _slot_row("w2", created_by="root"),
    ]
    resp = await _route.api_crew_timeline(_get(_state(rows, {}), "root"))
    group = {lane["key"]: lane["group"] for lane in json.loads(resp.text)["lanes"]}
    assert (group["w1"], group["w2"]) == ("interrupted", "waiting")
    # The rule is the Workers list's, which lists workers only.
    assert group["root"] == "waiting"


@pytest.mark.asyncio
async def test_a_lane_reads_a_running_workflow_as_the_workers_list_does(_route, monkeypatch):
    monkeypatch.setattr(_route, "_looping", lambda key: False)
    rows = [
        _slot_row("root", agent="kirocrew-conductor"),
        _slot_row("w1", created_by="root", interrupted=True),
        _slot_row("w2", created_by="root", interrupted=True),
    ]
    state = _state(rows, {})
    live = {
        key: SimpleNamespace(key=key, linked_session_key="", running=False, messages=[])
        for key in ("w1", "w2")
    }
    state.get_slot = live.get
    state.subagents = None
    # w1's turn ended with no reply, but its background workflow still runs.
    state.workflow_service = SimpleNamespace(
        registry=SimpleNamespace(has_pending_work_for=lambda key: key == "dashboard:w1")
    )
    resp = await _route.api_crew_timeline(_get(state, "root"))
    lanes = {lane["key"]: lane for lane in json.loads(resp.text)["lanes"]}
    assert (lanes["w1"]["status"], lanes["w1"]["group"]) == ("working", "working")
    assert (lanes["w2"]["status"], lanes["w2"]["group"]) == ("idle", "interrupted")


@pytest.mark.asyncio
async def test_the_route_counts_billed_turns_that_left_no_reply(_route, monkeypatch):
    rows = [_slot_row("root", agent="kirocrew-conductor")]
    windows = {
        "root": [
            _row("user", 0, "go"),
            _row("assistant", 4, "ok", turn_stats={"elapsed_ms": 4000, "credits": 0.2}),
            _row("tool", 8, "🔧 @kirocrew-dashboard/autonudge_stop", tool_call_id="stop"),
        ]
    }
    _billed(monkeypatch, {"root": [0.2, 0.1]})
    resp = await _route.api_crew_timeline(_get(_state(rows, windows), "root"))
    body = json.loads(resp.text)
    assert body["lanes"][0]["credits"] == 0.3
    assert body["credits"] == 0.3


@pytest.mark.asyncio
async def test_a_closed_worker_is_drawn_from_its_saved_transcript_under_its_saved_title(_route):
    rows = [_slot_row("root", agent="kirocrew-conductor")]
    windows = {"root": [_row("user", 0, "go"), _send(1, "gone", "s")]}
    log = _SavedLog(
        {"title": "Write the welcome note", "agent": "kirocrew-worker"},
        [
            _row("user", 2, "[sent by session root via session_send]\n\nhi"),
            _row("assistant", 6, "ok", turn_stats={"elapsed_ms": 4000, "credits": 0.3}),
        ],
    )
    resp = await _route.api_crew_timeline(_get(_state(rows, windows, log), "root"))
    body = json.loads(resp.text)
    gone = body["lanes"][-1]
    assert (gone["key"], gone["status"], gone["record"]) == ("gone", "closed", True)
    assert (gone["title"], gone["agent"]) == ("Write the welcome note", "kirocrew-worker")
    assert [bar["kind"] for bar in gone["segments"]] == ["turn"]
    assert gone["credits"] == 0.3
    assert body["handoffs"] == [{"from": "root", "to": "gone", "start": _at(1), "end": _at(2)}]
    assert "closed_worker_rows" not in body["gaps"]
    assert log.tail_reads == [("dashboard:gone", crew_workers_module().CLOSED_LANE_ROWS)]


@pytest.mark.asyncio
@pytest.mark.parametrize("saved", [[], OSError("gone")], ids=["no rows", "unreadable"])
async def test_a_closed_worker_with_no_record_says_so_in_the_gaps(_route, saved):
    rows = [_slot_row("root", agent="kirocrew-conductor")]
    windows = {"root": [_row("user", 0, "go")]}
    log = _SavedLog({"title": "Pick a lunch place"}, saved)
    resp = await _route.api_crew_timeline(_get(_state(rows, windows, log), "root"))
    body = json.loads(resp.text)
    gone = body["lanes"][-1]
    assert (gone["title"], gone["record"], gone["segments"]) == ("Pick a lunch place", False, [])
    assert "closed_worker_rows" in body["gaps"]


def crew_workers_module() -> Any:
    from kiro_crew.dashboard.handlers import crew_workers

    return crew_workers


@pytest.mark.asyncio
async def test_the_route_pairs_hand_offs_off_the_event_loop(_route, monkeypatch):
    """Pairing grows with a crew's seeds and sends, so it runs in a worker thread."""
    import threading

    from kiro_crew import crew_timeline as timeline_module

    loop_thread = threading.get_ident()
    seen: list[int] = []
    real = timeline_module.handoffs

    def spy(lanes):
        seen.append(threading.get_ident())
        return real(lanes)

    monkeypatch.setattr(timeline_module, "handoffs", spy)
    rows = [_slot_row("root", agent="kirocrew-conductor"), _slot_row("w1", created_by="root")]
    windows = {
        "root": [_row("user", 0, "go"), _send(1, "w1", "s")],
        "w1": [_row("user", 2, "[sent by session root via session_send]\n\nhi")],
    }
    resp = await _route.api_crew_timeline(_get(_state(rows, windows), "root"))
    assert json.loads(resp.text)["handoffs"][0]["to"] == "w1"
    assert seen and all(ident != loop_thread for ident in seen)


@pytest.mark.asyncio
async def test_the_route_redacts_what_the_rows_carry(_route):
    """G4: a permission row with a key in it reaches the browser redacted."""
    key = github_classic(seed=313)  # a synthetic token; a bare 40-character run stays visible
    rows = [_slot_row("root", agent="kirocrew-conductor")]
    windows = {
        "root": [
            _row("user", 0, "go"),
            _row("permission", 1, f"Run aws with {key}"),
            _row("error", 2, f"failed: {key}"),
            _row("assistant", 3, "ok"),
        ]
    }
    resp = await _route.api_crew_timeline(_get(_state(rows, windows), "root"))
    assert key not in resp.text


def test_a_lane_with_no_model_names_the_gateway_default(monkeypatch):
    from kiro_crew.config import live
    from kiro_crew.dashboard.handlers import crew_workers

    monkeypatch.setattr(
        live, "snapshot", lambda: SimpleNamespace(agent=SimpleNamespace(model="auto"))
    )
    assert crew_workers._lane_model({"model": "", "served_model": ""}) == {
        "model": "auto",
        "model_source": "default",
    }
    monkeypatch.setattr(live, "snapshot", lambda: None)
    assert crew_workers._lane_model({}) == {"model": "", "model_source": "default"}


@pytest.mark.asyncio
async def test_a_closed_root_is_drawn_from_saved_data_like_the_list_is(_route, monkeypatch):
    """The Timeline answers a closed known root as the worker list does: the
    conductor's lane from its saved transcript, first, then the live workers that
    still name it, then the closed ones. Not a 404 the List does not give."""
    crew_mode.note_roots(["root"])
    # The root's tab is gone; w1 is still open and still its worker.
    rows = [_slot_row("w1", created_by="root"), _slot_row("other")]
    windows = {"w1": [_row("user", 2, "[sent by session root via session_send]\n\nhi")]}

    class _Log(_SavedLog):
        def get_metadata(self, key: str) -> dict[str, Any]:
            return (
                {"title": "Toy Flag Review", "agent": "kirocrew-conductor"}
                if key == "dashboard:root"
                else {}
            )

        def read_messages_chained_tail(self, key: str, limit: int) -> list[dict[str, Any]]:
            self.tail_reads.append((key, limit))
            if key == "dashboard:root":
                return [_row("user", 0, "go"), _send(1, "w1", "s")]
            return []

    log = _Log({}, [])
    state = _state(rows, windows, log)
    state._slots = {"w1": object()}
    resp = await _route.api_crew_timeline(_get(state, "root"))
    assert resp.status == 200, resp.text
    body = json.loads(resp.text)
    assert [lane["key"] for lane in body["lanes"]] == ["root", "w1", "gone"]
    assert [lane["role"] for lane in body["lanes"]] == ["conductor", "worker", "worker"]
    root_lane = body["lanes"][0]
    assert (root_lane["status"], root_lane["record"], root_lane["title"]) == (
        "closed",
        True,
        "Toy Flag Review",
    )
    assert [bar["kind"] for bar in root_lane["segments"]] == ["tool"]
    # The saved send still pairs with the live worker's seed row.
    assert body["handoffs"] == [{"from": "root", "to": "w1", "start": _at(1), "end": _at(2)}]
    # A session that is no known root is still refused, and so is a live one that is no root.
    assert (await _route.api_crew_timeline(_get(state, "nope"))).status == 404
    live = _state([_slot_row("root")], {}, log)
    live._slots = {"root": object()}
    assert (await _route.api_crew_timeline(_get(live, "root"))).status == 404


@pytest.mark.asyncio
async def test_the_route_refuses_a_session_that_is_not_a_crew_mode_root(_route):
    resp = await _route.api_crew_timeline(_get(_state([_slot_row("other")], {}), "other"))
    assert resp.status == 404


@pytest.mark.asyncio
async def test_the_timeline_is_owner_only(monkeypatch):
    from kiro_crew.dashboard.handlers import crew_workers

    async def _allow(*_a: Any, **_k: Any) -> None:
        return None

    async def _deny(*_a: Any, **_k: Any) -> web.Response:
        return web.json_response({"code": "owner_only"}, status=403)

    monkeypatch.setattr(crew_workers, "_deny_app_caller", _allow)
    monkeypatch.setattr(crew_workers, "require_owner_dashboard_request", _deny)
    resp = await crew_workers.api_crew_timeline(_get(_state([], {}), "root"))
    assert resp.status == 403


def test_a_hand_off_pairs_a_send_named_by_stem_or_unique_title():
    """``session_send`` accepts a slot key, its transcript stem or an exact title, so
    the pairing reads all three; an ambiguous title pairs nothing."""

    def lanes_for(target: str, *, twin: bool = False) -> list[dict]:
        conductor = {
            "key": "root",
            "title": "Root",
            "sends": [{"ts": "2026-10-21T03:00:01+00:00", "to": target}],
            "seeds": [],
        }
        worker = {
            "key": "chat-7",
            "title": "Welcome note",
            "sends": [],
            "seeds": [{"ts": "2026-10-21T03:00:02+00:00", "from": "root"}],
        }
        out = [conductor, worker]
        if twin:
            out.append({"key": "chat-8", "title": "Welcome note", "sends": [], "seeds": []})
        return out

    for target in ("chat-7", "dashboard_chat-7", "welcome NOTE"):
        assert [h["to"] for h in crew_timeline.handoffs(lanes_for(target))] == ["chat-7"], target
    assert crew_timeline.handoffs(lanes_for("Welcome note", twin=True)) == []


# ── labels, malformed rows and the first dispatch ────────────────────────────


def test_a_secret_crossing_the_label_cut_is_redacted_whole():
    """The cut comes after the redaction, so no prefix of a token survives it."""
    secret = github_classic(seed=306)
    text = "🔧 " + "x" * 100 + secret
    lane = _lane([_row("tool", 1, text, tool_call_id="t1"), _row("user", 5)])
    raw = lane["segments"][0]["label"]
    assert secret in raw  # whole until it is redacted
    crew_timeline.redact_labels(lane, lambda s: s.replace(secret, "[x]"))
    label = lane["segments"][0]["label"]
    assert "ghp_" not in label and len(label) <= crew_timeline.LABEL_MAX


def test_a_failure_mark_keeps_its_longer_cut_after_redaction():
    lane = _lane([_row("error", 1, "e" * 500)])
    crew_timeline.redact_labels(lane, lambda s: s)
    assert len(lane["marks"][0]["label"]) == crew_timeline.FAILED_LABEL_MAX


@pytest.mark.parametrize("elapsed", [float("inf"), float("nan"), 10**30, -1])
def test_an_impossible_elapsed_draws_no_turn_and_does_not_crash(elapsed):
    lane = _lane([_row("user", 1), _row("assistant", 5, "a", turn_stats={"elapsed_ms": elapsed})])
    assert "turn" not in [bar["kind"] for bar in lane["segments"] if bar["end_bound"] == "recorded"]


def _create(seconds: float, title: str, tcid: str) -> dict[str, Any]:
    payload = {"tool_id": "kirocrew-dashboard::session_create", "arguments": {"title": title}}
    return _row(
        "tool",
        seconds,
        "🔧 @kirocrew-dashboard/session_create",
        tool_call_id=tcid,
        input=json.dumps(payload),
    )


def _seeded(sender: str, seconds: float, via: str) -> dict[str, Any]:
    return _row("user", seconds, f"[sent by session {sender} via session_{via}]\n\ndo it")


def test_the_first_dispatch_by_session_create_is_drawn():
    root = {"key": "root", "title": "Goal", **_lane([_create(10, "haiku", "c1")])}
    worker = {"key": "w1", "title": "haiku", **_lane([_seeded("root", 12, "create")])}
    other = {"key": "w2", "title": "other", **_lane([_seeded("root", 13, "create")])}
    links = crew_timeline.handoffs([root, worker, other])
    # The titled create is w1's; w2's seed has no matching create.
    assert [(link["from"], link["to"]) for link in links] == [("root", "w1")]
    assert links[0]["start"] == _at(10) and links[0]["end"] == _at(12)


def test_a_create_call_never_pairs_with_a_send_seed():
    root = {"key": "root", "title": "Goal", **_lane([_create(10, "", "c1")])}
    worker = {"key": "w1", "title": "w", **_lane([_seeded("root", 12, "send")])}
    assert crew_timeline.handoffs([root, worker]) == []


def _dispatch(seconds: float, tcid: str, **args: str) -> dict[str, Any]:
    payload = {"tool_id": "kirocrew-dashboard::work_dispatch", "arguments": args}
    return _row(
        "tool",
        seconds,
        "🔧 @kirocrew-dashboard/work_dispatch",
        tool_call_id=tcid,
        input=json.dumps(payload),
    )


def test_a_work_dispatch_seed_is_drawn_from_the_dispatch_call():
    """``work_dispatch`` opens the worker and seeds it ``via session_send``; the
    hand-off leaves at the call whose session title names the worker."""
    root = {
        "key": "root",
        "title": "Goal",
        **_lane([_dispatch(10, "d1", title="fix flake", session_title="worker A")]),
    }
    worker = {"key": "w1", "title": "worker A", **_lane([_seeded("root", 12, "send")])}
    other = {"key": "w2", "title": "fix flake", **_lane([_seeded("root", 13, "send")])}
    links = crew_timeline.handoffs([root, worker, other])
    assert [(link["from"], link["to"]) for link in links] == [("root", "w1")]
    assert links[0]["start"] == _at(10) and links[0]["end"] == _at(12)


def test_a_work_dispatch_without_a_session_title_names_the_item_title():
    root = {"key": "root", "title": "Goal", **_lane([_dispatch(10, "d1", title="fix flake")])}
    worker = {"key": "w1", "title": "fix flake", **_lane([_seeded("root", 12, "send")])}
    assert [link["to"] for link in crew_timeline.handoffs([root, worker])] == ["w1"]


def test_a_work_dispatch_never_pairs_with_a_create_seed():
    root = {"key": "root", "title": "Goal", **_lane([_dispatch(10, "d1", title="w")])}
    worker = {"key": "w1", "title": "w", **_lane([_seeded("root", 12, "create")])}
    assert crew_timeline.handoffs([root, worker]) == []


def test_two_workers_sharing_a_title_draw_no_dispatch_hand_off():
    """Two ``work_dispatch`` calls naming one title cannot be told apart, so
    neither worker is drawn from either call."""
    root = {
        "key": "root",
        "title": "Goal",
        **_lane([_dispatch(10, "d1", title="same"), _dispatch(11, "d2", title="same")]),
    }
    first = {"key": "w1", "title": "same", **_lane([_seeded("root", 12, "send")])}
    second = {"key": "w2", "title": "same", **_lane([_seeded("root", 13, "send")])}
    assert crew_timeline.handoffs([root, first, second]) == []


# ── bars and hand-offs are ordered by instant, not by their ISO text ─────────

# At the US fall-back 01:50-04:00 is 05:50Z, and the hour that follows reads
# 01:40-05:00 (06:40Z) and 01:55-05:00 (06:55Z). Text order would put the second
# call before the first.
_FALL_BACK = (
    ("2026-11-01T01:50:00-04:00", "first"),
    ("2026-11-01T01:40:00-05:00", "second"),
    ("2026-11-01T01:55:00-05:00", "third"),
)
_AFTER_FALL_BACK = datetime(2026, 11, 1, 8, 0, tzinfo=timezone.utc)


def _tool_at(ts: str, name: str) -> dict[str, Any]:
    return {
        "role": "tool",
        "content": f"🔧 @x/{name}",
        "ts": ts,
        "meta": {"tool_call_id": name},
    }


def _fall_back_lane(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return crew_timeline.derive_lane(rows, now=_AFTER_FALL_BACK, running=False, waiting_now=False)


def test_bars_across_a_clock_change_are_ordered_by_instant():
    lane = _fall_back_lane([_tool_at(ts, name) for ts, name in _FALL_BACK])
    assert [bar["label"] for bar in lane["segments"]] == ["@x/first", "@x/second", "@x/third"]
    assert [bar["start"] for bar in lane["segments"]] == [ts for ts, _ in _FALL_BACK]


def test_the_bar_cap_keeps_the_newest_bars_by_instant(monkeypatch):
    monkeypatch.setattr(crew_timeline, "MAX_SEGMENTS_PER_LANE", 2)
    lane = _fall_back_lane([_tool_at(ts, name) for ts, name in _FALL_BACK])
    assert lane["dropped_segments"] == 1
    assert [bar["label"] for bar in lane["segments"]] == ["@x/second", "@x/third"]


def test_bars_that_start_at_one_instant_keep_their_row_order_across_offsets():
    # 01:30-04:00 and 00:30-05:00 are both 05:30Z, so neither bar is earlier.
    rows = [
        _tool_at("2026-11-01T01:30:00-04:00", "a"),
        _tool_at("2026-11-01T00:30:00-05:00", "b"),
    ]
    assert [bar["label"] for bar in _fall_back_lane(rows)["segments"]] == ["@x/a", "@x/b"]


def test_hand_offs_across_a_clock_change_come_back_oldest_first():
    def conductor(sends: list[dict[str, str]]) -> dict[str, Any]:
        return {"key": "root", "title": "Root", "sends": sends, "seeds": []}

    def worker(key: str, landed: str) -> dict[str, Any]:
        return {
            "key": key,
            "title": key,
            "sends": [],
            "seeds": [{"ts": landed, "from": "root"}],
        }

    lanes = [
        conductor(
            [
                {"ts": "2026-11-01T01:50:00-04:00", "to": "w1"},
                {"ts": "2026-11-01T01:40:00-05:00", "to": "w2"},
            ]
        ),
        worker("w1", "2026-11-01T01:52:00-04:00"),
        worker("w2", "2026-11-01T01:45:00-05:00"),
    ]
    links = crew_timeline.handoffs(lanes)
    assert [(link["to"], link["start"]) for link in links] == [
        ("w1", "2026-11-01T01:50:00-04:00"),
        ("w2", "2026-11-01T01:40:00-05:00"),
    ]


def test_bars_on_one_offset_keep_every_field_of_the_lane():
    rows = [
        _row("user", 0, "go"),
        _row("tool", 2, "🔧 @x/one", tool_call_id="1"),
        _row("tool", 5, "🔧 @x/two", tool_call_id="2"),
        _row("assistant", 9, "done", turn_stats={"elapsed_ms": 8000, "credits": 0.5}),
    ]
    lane = _lane(rows)
    assert [(bar["kind"], bar["start"], bar["end"]) for bar in lane["segments"]] == [
        ("turn", _at(1), _at(9)),
        ("tool", _at(2), _at(5)),
        ("tool", _at(5), _at(9)),
    ]
    assert (lane["first_ts"], lane["last_ts"], lane["dropped_segments"]) == (
        _at(0),
        _at(9),
        0,
    )
    assert lane["credits"] == 0.5 and lane["marks"] == [] and lane["sends"] == []


def test_a_start_that_does_not_parse_sorts_first_instead_of_raising():
    assert crew_timeline._instant("2026-11-01T01:40:00-05:00") == datetime(
        2026, 11, 1, 6, 40, tzinfo=timezone.utc
    )
    for broken in ("", "nope", "2026-11-01T01:40:00"):
        assert crew_timeline._instant(broken) < crew_timeline._instant("0001-01-01T00:00:01+00:00")
