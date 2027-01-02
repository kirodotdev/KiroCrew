"""The ``crew_work`` slot field: a conductor's open ledger work, in brief, for its row.

Three promises. The summary counts what the row needs and nothing else (open items,
the ones still on a person, and per other open item its worker and the moment the
ledger's own ``is_stale`` flags it). A followed board's fold is kept, and a one-row
``slot_patch`` is pushed only when its open items moved. The slot frame follows each
live Crew Mode root, primes it once, and releases a root that left the frame.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kiro_crew.crew_log import bus
from kiro_crew.dashboard import crew_work
from kiro_crew.dashboard.handlers.crew_log import CrewLogPublisher
from kiro_crew.dashboard.state_parts import slots_frame
from kiro_crew.work_ledger import DEFAULT_STALE_WINDOW_SECS

NOW = datetime(2026, 11, 1, 6, 0, tzinfo=timezone.utc)
NOW_MS = int(NOW.timestamp() * 1000)
WINDOW_MS = int(DEFAULT_STALE_WINDOW_SECS * 1000)


@pytest.fixture(autouse=True)
def _clean():
    bus.reset_for_tests()
    crew_work.forget_for_tests()
    yield
    crew_work.forget_for_tests()
    bus.reset_for_tests()


def _stamp(minutes_ago: float) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).isoformat()


def _item(item_id: str, **over):
    base = {
        "item_id": item_id,
        "title": item_id,
        "state": "open",
        "worker_session_key": "dashboard:chat-w",
        "status": "progress",
        "reason": None,
        "last_report_at": _stamp(5),
        "created_at": _stamp(60),
        "decided_at": None,
    }
    base.update(over)
    return base


#: The conductor's ask record: only a question it vetted is the person's.
ASK = {"what": "pick one", "options": [], "written_at": "2026-11-01T05:59:00+00:00"}


def _summary(items, *, closed=(), looping=()):
    return crew_work.summarize(
        items, closed=lambda k: k in closed, looping=lambda k: k in looping, now=NOW
    )


def test_summary_counts_open_items_and_splits_out_the_person():
    summary = _summary(
        [
            _item("a"),
            _item("b", status="question", reason="needs_human", ask=ASK),
            _item("c", status="blocked", reason="approval", ask=ASK),
            _item("e", status="question"),
        ]
    )
    assert summary["open"] == 4
    assert summary["person"] == 2
    # Each person-waiting item names its worker, so the row can count it once.
    assert summary["person_workers"] == ["chat-w", "chat-w"]
    a, e = summary["items"]
    assert a == {
        "worker": "chat-w",
        "stale_at_ms": NOW_MS - 5 * 60_000 + WINDOW_MS,
        "looping": False,
    }
    # A question for the conductor: the ledger never flags it while the move is not
    # the worker's.
    assert e["stale_at_ms"] == 0


def test_a_person_wait_with_no_local_worker_names_none():
    remote = _item("r", status="blocked", reason="approval", worker_instance_id="peer-1", ask=ASK)
    unbound = _item("u", status="question", reason="needs_human", worker_session_key="", ask=ASK)
    assert _summary([remote, unbound])["person_workers"] == ["", ""]


def test_an_answered_person_wait_is_the_worker_s_again():
    answered = _item("b", status="question", reason="needs_human", decided_at=_stamp(2))
    summary = _summary([answered])
    assert summary["person"] == 0
    (only,) = summary["items"]
    assert only["stale_at_ms"] == NOW_MS - 2 * 60_000 + WINDOW_MS


def test_a_standing_ask_is_never_stalled_and_a_decide_for_a_hold_is():
    # The person put the item on hold and the conductor left its ask standing: an
    # hour of quiet still counts it as the person's, never as stalled.
    asked = dict(ASK, written_at=_stamp(59))
    held = _item("h", status="question", reason="needs_human", last_report_at=_stamp(60), ask=asked)
    summary = _summary([held])
    assert (summary["person"], summary["items"]) == (1, [])
    # A `decide` clears the ask, so the same quiet item is its worker's: stale now.
    decided = _item(
        "h",
        status="question",
        reason="needs_human",
        last_report_at=_stamp(60),
        decided_at=_stamp(30),
    )
    summary = _summary([decided])
    assert summary["person"] == 0
    assert summary["items"][0]["stale_at_ms"] == NOW_MS


def test_a_quiet_item_is_stale_now_and_a_looping_worker_never():
    quiet = _item("q", last_report_at=_stamp(40))
    assert _summary([quiet])["items"][0]["stale_at_ms"] == NOW_MS
    looped = _summary([quiet], looping={"dashboard:chat-w"})["items"][0]
    assert looped["stale_at_ms"] == 0
    # The row reads the loop itself, so a worker waiting on CI shows as running.
    assert looped["looping"] is True


def test_a_worker_waiting_until_a_time_is_not_stalled_before_it():
    """A ``progress`` report naming ``wake_at`` is a wait the worker declared,
    so the row's stall clock starts when that wait ends, not at the report."""
    wake = NOW + timedelta(hours=2)
    waiting = _item("w", last_report_at=_stamp(40), wake_at=wake.isoformat())
    (only,) = _summary([waiting])["items"]
    assert only["stale_at_ms"] == int(wake.timestamp() * 1000) + WINDOW_MS
    # A wait that already ended leaves the report's own window in force.
    ended = _item("e", last_report_at=_stamp(40), wake_at=_stamp(30))
    assert _summary([ended])["items"][0]["stale_at_ms"] == NOW_MS


def test_a_looping_worker_whose_question_the_conductor_owes_is_not_shown_running():
    """The move is the conductor's: the row keeps it a wait, loop or not."""
    asked = _item("q", status="question", last_report_at=_stamp(2))
    (only,) = _summary([asked], looping={"dashboard:chat-w"})["items"]
    assert only["looping"] is False


def test_a_closed_worker_that_reported_is_stale_at_once():
    assert _summary([_item("a")], closed={"dashboard:chat-w"})["items"][0]["stale_at_ms"] == NOW_MS


def test_a_remote_worker_is_never_flagged_stalled_here():
    quiet = _item("r", worker_instance_id="peer-1", last_report_at=_stamp(40))
    (only,) = _summary([quiet], closed={"dashboard:chat-w"})["items"]
    assert only == {"worker": "", "stale_at_ms": 0, "looping": False, "remote_running_until_ms": 0}


def _record(
    running=True, pending=False, crew="connected", ingested=_stamp(1), roster=True, read_at=None
):
    return SimpleNamespace(
        running=running,
        pending_approval=pending,
        crew_state=crew,
        ingested_at=ingested,
        roster_read=roster,
        roster_read_at=read_at or (ingested if roster else None),
    )


def _remote_board(monkeypatch) -> list[str]:
    from kiro_crew.crew_log import slot_prime

    monkeypatch.setattr(slot_prime, "schedule", lambda *a, **k: True)
    heard: list[str] = []
    crew_work.set_listener(heard.append)
    crew_work.follow("chat-7", ("chat-7", "dashboard:chat-7"))
    crew_work.remember("chat-7", {"items": [_item("r", worker_instance_id="peer-1")]})
    heard.clear()
    return heard


def test_a_remote_worker_running_on_its_stored_record_reads_running_until_its_bound(
    monkeypatch,
):
    from kiro_crew.work_ledger import REMOTE_PULL_FRESH_SECS

    heard = _remote_board(monkeypatch)
    crew_work.remote_moved("dashboard:chat-7", "r", _record())
    assert heard == ["chat-7"]
    (only,) = crew_work.summary_for_state("chat-7", SimpleNamespace(_slots={}), NOW)["items"]
    ingested = (NOW - timedelta(minutes=1)).timestamp()
    assert only["remote_running_until_ms"] == int((ingested + REMOTE_PULL_FRESH_SECS) * 1000)
    assert only["looping"] is False
    crew_work.remote_moved("chat-7", "r", _record())
    assert heard == ["chat-7"]


def test_a_pull_that_did_not_read_the_roster_never_renews_the_running_bound(monkeypatch):
    from kiro_crew.work_ledger import REMOTE_PULL_FRESH_SECS

    heard = _remote_board(monkeypatch)
    crew_work.remote_moved("chat-7", "r", _record(ingested=_stamp(9)))
    crew_work.remote_moved(
        "chat-7", "r", _record(ingested=_stamp(0), roster=False, read_at=_stamp(9))
    )
    (only,) = crew_work.summary_for_state("chat-7", SimpleNamespace(_slots={}), NOW)["items"]
    read_at = (NOW - timedelta(minutes=9)).timestamp()
    assert only["remote_running_until_ms"] == int((read_at + REMOTE_PULL_FRESH_SECS) * 1000)
    assert heard == ["chat-7"]


def test_an_unread_roster_with_no_earlier_bound_never_reads_running(monkeypatch):
    heard = _remote_board(monkeypatch)
    crew_work.remote_moved("chat-7", "r", _record(ingested=_stamp(0), roster=False))
    (only,) = crew_work.summary_for_state("chat-7", SimpleNamespace(_slots={}), NOW)["items"]
    assert only["remote_running_until_ms"] == 0
    assert heard == []


def test_a_standing_ask_on_a_remote_worker_inside_its_running_bound_reads_running():
    from kiro_crew.work_ledger import REMOTE_PULL_FRESH_SECS

    asked = _item(
        "r", status="question", reason="needs_human", worker_instance_id="peer-1", ask=ASK
    )
    bound = NOW_MS + 60_000
    summary = crew_work.summarize(
        [asked],
        closed=lambda _k: False,
        looping=lambda _k: False,
        remote_running_until=lambda _i: bound,
        now=NOW,
    )
    assert summary["person"] == 0
    assert summary["items"] == [
        {
            "worker": "",
            "stale_at_ms": 0,
            "looping": False,
            "remote_running_until_ms": bound,
            "asked": True,
        }
    ]
    far = NOW_MS + 3 * REMOTE_PULL_FRESH_SECS * 1000
    for until in (0, NOW_MS - 1, far):
        summary = crew_work.summarize(
            [asked],
            closed=lambda _k: False,
            looping=lambda _k: False,
            remote_running_until=lambda _i, u=until: u,
            now=NOW,
        )
        assert (summary["person"], summary["items"]) == (1, [])


def test_a_standing_ask_on_a_running_remote_worker_past_the_list_limit_stays_on_the_person():
    filler = [
        _item(f"l{n}", worker_instance_id="peer-1") for n in range(crew_work.CREW_WORK_ITEM_LIMIT)
    ]
    asked = _item(
        "r", status="question", reason="needs_human", worker_instance_id="peer-1", ask=ASK
    )
    summary = crew_work.summarize(
        [*filler, asked],
        closed=lambda _k: False,
        looping=lambda _k: False,
        remote_running_until=lambda _i: NOW_MS + 60_000,
        now=NOW,
    )
    assert summary["person"] == 1
    assert len(summary["items"]) == crew_work.CREW_WORK_ITEM_LIMIT
    assert not any(entry.get("asked") for entry in summary["items"])


@pytest.mark.parametrize(
    "record",
    [
        _record(pending=True),
        _record(running=False),
        _record(crew="disconnected"),
        _record(ingested=None),
        _record(ingested=_stamp(60)),
        _record(ingested=(NOW + timedelta(hours=1)).isoformat()),
        _record(pending=True, roster=False),
        _record(running=False, roster=False),
        _record(crew="disconnected", roster=False),
    ],
)
def test_a_remote_worker_on_an_approval_or_not_running_or_down_never_reads_running(
    monkeypatch, record
):
    heard = _remote_board(monkeypatch)
    crew_work.remote_moved("chat-7", "r", _record())
    crew_work.remote_moved("chat-7", "r", record)
    (only,) = crew_work.summary_for_state("chat-7", SimpleNamespace(_slots={}), NOW)["items"]
    assert only["remote_running_until_ms"] == 0
    assert heard == ["chat-7", "chat-7"]


def test_a_remote_record_written_before_its_board_folds_is_kept_with_no_push(monkeypatch):
    from kiro_crew.crew_log import slot_prime

    monkeypatch.setattr(slot_prime, "schedule", lambda *a, **k: True)
    heard: list[str] = []
    crew_work.set_listener(heard.append)
    crew_work.follow("chat-9", ("chat-9", "dashboard:chat-9"))
    crew_work.remote_moved("chat-9", "r", _record())
    assert heard == []
    crew_work.remember("chat-9", {"items": [_item("r", worker_instance_id="peer-1")]})
    (only,) = crew_work.summary_for_state("chat-9", SimpleNamespace(_slots={}), NOW)["items"]
    assert only["remote_running_until_ms"] > 0


def test_a_remote_record_for_a_board_not_followed_keeps_nothing(monkeypatch):
    _remote_board(monkeypatch)
    crew_work.remote_moved("chat-9", "r", _record())
    crew_work.remote_moved("dashboard:chat-9", "n", _record())
    assert crew_work._remote_running == {}
    crew_work.follow("chat-9", ("chat-9", "dashboard:chat-9"))
    crew_work.remote_moved("chat-9", "r", _record())
    assert list(crew_work._remote_running) == [("chat-9", "r")]


def test_a_fold_that_predates_a_new_remote_item_keeps_its_running_answer(monkeypatch):
    _remote_board(monkeypatch)
    crew_work.remote_moved("chat-7", "n", _record())
    crew_work.remember("chat-7", {"items": [_item("r", worker_instance_id="peer-1"), _item("x")]})
    crew_work.remember(
        "chat-7",
        {
            "items": [
                _item("r", worker_instance_id="peer-1"),
                _item("n", worker_instance_id="peer-2"),
            ]
        },
    )
    remote = crew_work.summary_for_state("chat-7", SimpleNamespace(_slots={}), NOW)["items"]
    assert [entry["remote_running_until_ms"] > 0 for entry in remote] == [False, True]


def test_a_closed_remote_item_drops_its_running_answer(monkeypatch):
    _remote_board(monkeypatch)
    crew_work.remote_moved("chat-7", "r", _record())
    crew_work.remember(
        "chat-7", {"items": [_item("r", worker_instance_id="peer-1", state="accepted")]}
    )
    crew_work.remember("chat-7", {"items": [_item("r", worker_instance_id="peer-1")]})
    (only,) = crew_work.summary_for_state("chat-7", SimpleNamespace(_slots={}), NOW)["items"]
    assert only["remote_running_until_ms"] == 0


def test_a_failing_row_refresh_does_not_fail_the_record_write(monkeypatch):
    from kiro_crew import work_ledger

    calls: list[str] = []

    def boom(_board, item_id, _record):
        calls.append(item_id)
        raise ValueError("boom")

    monkeypatch.setattr(crew_work, "remote_moved", boom)
    work_ledger.write_remote_state("chat-7", "it_0000000a", work_ledger.RemoteState(running=True))
    stored = work_ledger.read_remote_state("chat-7", "it_0000000a")
    assert stored is not None and stored.running is True
    assert calls == ["it_0000000a"]


def test_the_test_reset_drops_every_board_and_the_listener(monkeypatch):
    _remote_board(monkeypatch)
    crew_work.remember("chat-7", {"items": [_item("r", worker_instance_id="peer-1")]}, 2)
    crew_work.remote_moved("chat-7", "r", _record())
    crew_work.remote_moved("chat-9", "n", _record())
    state = ("_items", "_closed", "_followed", "_revisions", "_primed", "_slot_of_board")
    assert all(getattr(crew_work, name) for name in (*state, "_remote_running"))
    assert crew_work._listener is not None
    crew_work.forget_for_tests()
    assert not any(getattr(crew_work, name) for name in (*state, "_remote_running"))
    assert crew_work._listener is None


def test_a_released_board_forgets_its_remote_running_answers(monkeypatch):
    _remote_board(monkeypatch)
    crew_work.remote_moved("chat-7", "r", _record())
    crew_work.retain(())
    _remote_board(monkeypatch)
    (only,) = crew_work.summary_for_state("chat-7", SimpleNamespace(_slots={}), NOW)["items"]
    assert only["remote_running_until_ms"] == 0


@pytest.mark.parametrize("no_worker", [None, ""])
@pytest.mark.parametrize("minutes_ago", [1, 60])
def test_an_item_with_no_worker_and_no_report_is_never_stalled(no_worker, minutes_ago):
    """The Board reads it Not started: there is no crew member to call stalled."""
    planned = _item(
        "p",
        worker_session_key=no_worker,
        status=None,
        last_report_at=None,
        created_at=_stamp(minutes_ago),
    )
    summary = _summary([planned])
    assert summary["open"] == 1
    assert summary["items"] == [{"worker": "", "stale_at_ms": 0, "looping": False}]


def test_a_silent_worker_and_a_reported_item_that_lost_its_worker_still_stall():
    silent = _item("s", status=None, last_report_at=None)
    released = _item("r", worker_session_key=None, last_report_at=_stamp(40))
    items = _summary([silent, released])["items"]
    assert [i["stale_at_ms"] for i in items] == [NOW_MS, NOW_MS]


def test_remember_keeps_open_items_by_slot_and_reports_only_a_move():
    value = {"items": [_item("a"), _item("d", state="accepted")]}
    assert crew_work.remember("dashboard:chat-7", value) == "chat-7"
    assert crew_work.remember("dashboard:chat-7", value) is None
    assert crew_work.remember("dashboard:chat-7", {"items": "nope"}) is None
    assert crew_work.remember("dashboard:chat-7", None) is None
    state = SimpleNamespace(_slots={})
    assert crew_work.summary_for_state("chat-7", state)["open"] == 1
    assert crew_work.summary_for_state("chat-8", state) is None


def _fold_event(key: str, value, revision: int = 3):
    return bus.FoldAdvanced(
        scope=bus.SCOPE_SLOT, key=key, fold="work", revision=revision, value=value, seq=1
    )


def test_a_followed_board_s_fold_pushes_one_row_patch_when_it_moves(monkeypatch):
    from kiro_crew.crew_log import slot_prime

    monkeypatch.setattr(slot_prime, "schedule", lambda *a, **k: True)
    state = MagicMock()
    state._slots = {"chat-7": object()}
    state._has_legacy_slots_audience.return_value = False
    state._has_slot_patch_clients.return_value = True
    publisher = CrewLogPublisher(state)
    loop = MagicMock()
    loop.call_soon_threadsafe.side_effect = lambda fn, *args: fn(*args)
    publisher._loop = loop
    crew_work.set_listener(publisher.on_crew_work)
    crew_work.follow("chat-7", ("chat-7", "dashboard:chat-7"))

    value = {"items": [_item("a")]}
    bus.publish(bus.FOLD_ADVANCED, _fold_event("dashboard:chat-7", value))
    bus.publish(bus.FOLD_ADVANCED, _fold_event("dashboard:chat-7", value, revision=4))
    # A board nobody follows is heard by nothing here.
    bus.publish(bus.FOLD_ADVANCED, _fold_event("dashboard:chat-8", value))

    state._send_slot_patch.assert_called_once()
    (frame,), _ = state._send_slot_patch.call_args
    (row,) = frame["slots"]
    assert row["key"] == "chat-7"
    assert row[crew_work.CREW_WORK_FIELD]["open"] == 1
    assert crew_work.summary_for_state("chat-8", state) is None


def test_following_keeps_other_boards_on_demand_and_retain_releases(monkeypatch):
    from kiro_crew.crew_log import slot_prime

    monkeypatch.setattr(slot_prime, "schedule", lambda *a, **k: True)
    crew_work.follow("chat-7", ("chat-7", "dashboard:chat-7"))
    wanted = lambda key: bus.has_subscriber(  # noqa: E731
        bus.FOLD_ADVANCED, scope=bus.SCOPE_SLOT, key=key, fold="work"
    )
    assert wanted("dashboard:chat-7")
    assert not wanted("dashboard:chat-8")
    crew_work.retain([])
    assert not wanted("dashboard:chat-7")


def test_a_delta_event_s_whole_value_is_read_from_the_publish(monkeypatch):
    from kiro_crew.crew_log import eager

    monkeypatch.setattr(eager, "published_value", lambda key, fold, rev: {"items": [_item("a")]})
    crew_work._on_fold(SimpleNamespace(key="chat-9", fold="work", revision=2, value=None))
    assert crew_work.summary_for_state("chat-9", SimpleNamespace(_slots={}))["open"] == 1


def test_slot_frame_follows_each_root_and_primes_it_once(monkeypatch):
    from kiro_crew.crew_log import slot_prime

    primed: list[tuple[str, str]] = []
    monkeypatch.setattr(
        slot_prime, "schedule", lambda slot, name, **_: primed.append((slot, name)) or True
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_utils.effective_session_key",
        lambda slot: f"dashboard:{slot.key}",
    )
    crew_work.remember("chat-1", {"items": [_item("a")]})
    state = SimpleNamespace(
        _slots={key: SimpleNamespace(key=key) for key in ("chat-1", "chat-2", "chat-3")}
    )
    rows = [
        {"key": "chat-1", "crew_mode_root": True},
        {"key": "chat-2", "crew_mode_root": True},
        {"key": "chat-3"},
    ]

    slots_frame._attach_crew_work(state, rows)  # type: ignore[arg-type]
    slots_frame._attach_crew_work(state, rows)  # type: ignore[arg-type]

    assert rows[0]["crew_work"]["open"] == 1
    assert "crew_work" not in rows[1] and "crew_work" not in rows[2]
    # Only a root with nothing held is primed, once, under its ledger key.
    assert primed == [("chat-2", "work")]
    assert not bus.has_subscriber(
        bus.FOLD_ADVANCED, scope=bus.SCOPE_SLOT, key="chat-3", fold="work"
    )


def test_slot_frame_follows_a_sub_conductor_and_not_a_plain_worker(monkeypatch):
    from kiro_crew.crew_log import slot_prime

    monkeypatch.setattr(slot_prime, "schedule", lambda *_a, **_k: True)
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_utils.effective_session_key",
        lambda slot: f"dashboard:{slot.key}",
    )
    crew_work.remember("chat-sub", {"items": [_item("g")]})
    keys = ("chat-root", "chat-sub", "chat-grand", "chat-w")
    state = SimpleNamespace(_slots={key: SimpleNamespace(key=key) for key in keys})
    rows = [
        {"key": "chat-sub", "crew_root": "chat-root", "crew_dispatched_by": "chat-root"},
        {"key": "chat-grand", "crew_root": "chat-root", "crew_dispatched_by": "chat-sub"},
        {"key": "chat-w", "crew_root": "chat-root", "crew_dispatched_by": "chat-root"},
        {"key": "chat-root", "crew_mode_root": True},
    ]

    slots_frame._attach_crew_work(state, rows)  # type: ignore[arg-type]

    # The sub-conductor's board holds its grandchild's item, so its row carries it.
    assert rows[0]["crew_work"]["open"] == 1
    assert "crew_work" not in rows[1] and "crew_work" not in rows[2]
    assert bus.has_subscriber(bus.FOLD_ADVANCED, scope=bus.SCOPE_SLOT, key="chat-sub", fold="work")
    for key in ("chat-grand", "chat-w"):
        assert not bus.has_subscriber(bus.FOLD_ADVANCED, scope=bus.SCOPE_SLOT, key=key, fold="work")

    # The grandchild finished and left: the sub-conductor dispatches no one live,
    # and its board is released.
    slots_frame._attach_crew_work(state, [rows[0], rows[2], rows[3]])  # type: ignore[arg-type]
    assert not bus.has_subscriber(
        bus.FOLD_ADVANCED, scope=bus.SCOPE_SLOT, key="chat-sub", fold="work"
    )


def test_a_channel_board_s_fold_lands_on_the_slot_it_is_shown_under(monkeypatch):
    from kiro_crew.crew_log import slot_prime

    primed: list[str] = []
    monkeypatch.setattr(slot_prime, "schedule", lambda slot, name, **_: primed.append(slot) or True)
    crew_work.follow("discord_agent_direct_1", ("discord:agent:direct:1", "discord_agent_direct_1"))
    assert primed == ["discord:agent:direct:1"]
    bus.publish(bus.FOLD_ADVANCED, _fold_event("discord:agent:direct:1", {"items": [_item("a")]}))
    state = SimpleNamespace(_slots={})
    assert crew_work.summary_for_state("discord_agent_direct_1", state)["open"] == 1
    crew_work.retain([])
    assert crew_work.summary_for_state("discord_agent_direct_1", state) is None


def test_a_worker_loop_change_refreshes_the_boards_naming_it():
    heard: list[str] = []
    crew_work.set_listener(heard.append)
    crew_work.remember("chat-1", {"items": [_item("a")]})
    crew_work.remember("chat-2", {"items": [_item("b", worker_session_key="chat-other")]})
    crew_work.worker_loop_moved("dashboard:chat-w")
    assert heard == ["chat-1"]


def test_a_person_s_steer_after_the_ask_answers_it():
    asked = _item(
        "b",
        status="question",
        reason="needs_human",
        ask=ASK,
        events=[{"ts": _stamp(1), "kind": "steer", "text": "use the blue one"}],
    )
    assert _summary([asked])["person"] == 0
    older = dict(asked, events=[{"ts": _stamp(30), "kind": "steer", "text": "old"}])
    assert _summary([older])["person"] == 1


def test_an_older_publish_never_replaces_newer_items():
    assert crew_work.remember("chat-7", {"items": [_item("a")]}, 5) == "chat-7"
    stale = {"items": [_item("a", status="question", reason="needs_human")]}
    assert crew_work.remember("chat-7", stale, 4) is None
    assert crew_work.summary_for_state("chat-7", SimpleNamespace(_slots={}))["person"] == 0


def test_a_peer_report_stamp_with_no_offset_does_not_break_the_answer_check():
    remote = _item(
        "p",
        status="blocked",
        reason="needs_human",
        worker_instance_id="peer-1",
        last_report_at="2026-11-01T05:50:00",
        events=[{"ts": _stamp(2), "kind": "decision", "text": "go"}],
    )
    summary = _summary([remote])
    assert summary["open"] == 1


def test_a_steer_before_a_new_question_in_the_same_second_does_not_answer_it():
    same = _stamp(1)
    asked = _item(
        "b",
        status="question",
        reason="needs_human",
        last_report_at=same,
        events=[
            {"ts": same, "kind": "steer", "text": "earlier"},
            {"ts": same, "kind": "report", "status": "question", "text": "which one?"},
            {"ts": same, "kind": "ask", "text": ""},
        ],
        ask=ASK,
    )
    assert _summary([asked])["person"] == 1
    answered = dict(asked, events=[*asked["events"], {"ts": same, "kind": "steer", "text": "blue"}])
    assert _summary([answered])["person"] == 0


def _loop(cycle_count: int, max_cycles: int = 24, kind: str = "work-ledger"):
    from kiro_crew.monitoring.models import MONITOR_STATE_VERSION

    return SimpleNamespace(
        id="loop-1",
        active=True,
        approval_stalled=False,
        max_cycles=max_cycles,
        cycle_count=cycle_count,
        max_runtime_secs=0,
        created_ts=0,
        monitor=SimpleNamespace(kind=kind, version=MONITOR_STATE_VERSION),
    )


@pytest.mark.parametrize(
    ("loop", "expected"),
    [
        # A live patrol whose next fire is pending: the conductor picks stalls up.
        (_loop(cycle_count=3), True),
        # A live loop that watches a pull request never sweeps the ledger.
        (_loop(cycle_count=3, kind="github-pr"), False),
        # A one-shot monitor that already fired: the timer stops it at the cap
        # without firing again, so it wakes nobody.
        (_loop(cycle_count=1, max_cycles=1), False),
        (None, False),
    ],
)
def test_the_row_says_whether_the_conductor_holds_a_live_loop(monkeypatch, loop, expected):
    import kiro_crew.autonudge as autonudge

    loops = {"chat-7": loop}
    monkeypatch.setattr(autonudge, "get_instance", lambda: SimpleNamespace(get_by_slot=loops.get))
    crew_work.remember("chat-7", {"items": [_item("a")]})
    summary = crew_work.summary_for_state("chat-7", SimpleNamespace(_slots={}))
    assert summary["conductor_looping"] is expected


def test_a_conductor_s_own_loop_change_refreshes_its_board():
    heard: list[str] = []
    crew_work.set_listener(heard.append)
    crew_work.remember("chat-7", {"items": [_item("a")]})
    crew_work.worker_loop_moved("chat-7")
    assert heard == ["chat-7"]


def test_a_channel_conductor_s_own_loop_change_refreshes_the_slot_it_is_shown_under(
    monkeypatch,
):
    from kiro_crew.crew_log import slot_prime

    monkeypatch.setattr(slot_prime, "schedule", lambda *a, **k: True)
    heard: list[str] = []
    crew_work.set_listener(heard.append)
    crew_work.follow("discord_agent_direct_1", ("discord:agent:direct:1", "discord_agent_direct_1"))
    crew_work.remember("discord:agent:direct:1", {"items": [_item("a")]})
    heard.clear()
    # The loop frame names the channel session key, not the dashboard slot.
    crew_work.worker_loop_moved("discord:agent:direct:1")
    assert heard == ["discord_agent_direct_1"]


@pytest.mark.parametrize(("loop", "expected"), [(_loop(cycle_count=3), True), (None, False)])
def test_a_channel_conductor_s_loop_is_found_under_its_session_key(monkeypatch, loop, expected):
    import kiro_crew.autonudge as autonudge
    from kiro_crew.crew_log import slot_prime

    monkeypatch.setattr(slot_prime, "schedule", lambda *a, **k: True)
    # The loop is bound under the channel session key, never the dashboard slot name.
    loops = {"discord:agent:direct:1": loop}
    monkeypatch.setattr(autonudge, "get_instance", lambda: SimpleNamespace(get_by_slot=loops.get))
    crew_work.follow("discord_agent_direct_1", ("discord:agent:direct:1", "discord_agent_direct_1"))
    crew_work.remember("discord:agent:direct:1", {"items": [_item("a")]})
    summary = crew_work.summary_for_state("discord_agent_direct_1", SimpleNamespace(_slots={}))
    assert summary["conductor_looping"] is expected


def test_a_question_the_conductor_has_not_vetted_is_not_the_person_s():
    unvetted = _item("b", status="question", reason="needs_human")
    assert _summary([unvetted])["person"] == 0
    # A record a newer report superseded is not current either.
    stale = _item(
        "c",
        status="question",
        reason="needs_human",
        ask=ASK,
        events=[
            {"ts": _stamp(3), "kind": "ask", "text": ""},
            {"ts": _stamp(2), "kind": "report", "status": "question", "text": "and now?"},
        ],
    )
    assert _summary([stale])["person"] == 0
    vetted = dict(stale, events=[*stale["events"], {"ts": _stamp(1), "kind": "ask", "text": ""}])
    assert _summary([vetted])["person"] == 1
