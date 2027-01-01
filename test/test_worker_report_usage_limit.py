"""A worker's report survives a wake turn that a spent usage limit refused.

``mate_thread_wakes._flush`` takes a Bot's pending worker reports off before it starts
the wake turn that carries them. When the provider refuses that turn for a spent usage
limit, the reports stay owed and reach the Bot once the limit has reset. No wake is sent
into a limit that holds, and nothing sends a refused wake by itself: it goes out with the
chat's next ask after the hold (a turn end or report there, or a wake someone asks for).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
import real_data_home
from mate_wake_helpers import wakes_reach_the_model
from test_mate_thread_wakes import _SIGN_IN, _WAITING, _sign_in_setup
from wake_scenario import run

from kiro_crew import crewmate_prompts
from kiro_crew import members as members_mod
from kiro_crew import usage_limit_pause
from kiro_crew.constants import SUBAGENT_COMPLETION_META_KEY, SUBAGENT_COMPLETION_PREFIX
from kiro_crew.dashboard import limit_continue
from kiro_crew.dashboard import mate_thread_wakes as wakes
from kiro_crew.dashboard import mate_welcome
from kiro_crew.dashboard.chat_utils import USAGE_LIMIT_KIND
from kiro_crew.dashboard.system_notices import TASKRUNNER_NOTICE_KIND
from kiro_crew.testing.links import make_dir_link
from kiro_crew.testing.wait import async_wait_until

WORKERS = 5


@pytest.mark.usefixtures("close_skills_loaders", "close_subagent_managers")
@pytest.mark.parametrize("follow", ["message", "resume"])
@pytest.mark.asyncio
async def test_reports_refused_by_a_spent_usage_limit_reach_the_bot_after_the_reset(
    tmp_path, follow
):
    seen = await run(tmp_path, "usage_limit", WORKERS, follow=follow)
    # One wake carried every report and met the limit; none was sent into it again.
    assert (seen["failed_wakes"], seen["in_failed_wake"]) == (1, WORKERS)
    assert seen["error_kinds"] == ["usage_limit"]
    assert seen["owed_after_wake"] == WORKERS
    assert seen["later_prompts"] >= 3
    assert seen["lost"] == 0, seen
    assert seen["owed_at_end"] == 0


@pytest.mark.usefixtures("close_skills_loaders", "close_subagent_managers")
@pytest.mark.asyncio
async def test_a_cleanup_and_a_message_while_the_limit_refuses_the_wake_lose_no_report(tmp_path):
    seen = await run(tmp_path, "usage_limit", 1, crossed=True)
    assert (seen["told_once"], seen["lost"], seen["owed_at_end"]) == (1, 0, 0), seen


@pytest.mark.usefixtures("close_skills_loaders", "close_subagent_managers")
@pytest.mark.parametrize("failure", [None, "http_500", "process_died"])
@pytest.mark.asyncio
async def test_control_a_clean_wake_and_a_retried_one_lose_nothing(tmp_path, failure):
    seen = await run(tmp_path, failure, WORKERS)
    assert seen["in_failed_wake"] == (0 if failure is None else WORKERS)
    assert seen["error_kinds"].count("usage_limit") == 0
    assert seen["lost"] == 0
    assert seen["owed_at_end"] == 0


@pytest.mark.usefixtures("close_skills_loaders", "close_subagent_managers")
@pytest.mark.parametrize("first", ["http_500", "http_500+http_500"])
@pytest.mark.asyncio
async def test_reports_stay_owed_when_the_retry_of_a_failed_wake_meets_the_limit(tmp_path, first):
    seen = await run(tmp_path, f"{first}+usage_limit", WORKERS)
    assert seen["error_kinds"][-1] == "usage_limit"
    assert seen["owed_after_wake"] == WORKERS
    assert seen["told_once"] == WORKERS, seen
    assert seen["owed_at_end"] == 0


@pytest.mark.usefixtures("close_skills_loaders", "close_subagent_managers")
@pytest.mark.parametrize(
    "failure",
    [
        "http_500",
        "http_500+http_500",
        "process_died",
        # The new session is sent the chat's history, with the reports in it.
        "process_died+usage_limit",
        "http_500+process_died+usage_limit",
        "process_died+http_500+usage_limit",
    ],
)
@pytest.mark.asyncio
async def test_a_failed_wake_the_bot_still_hears_of_sends_each_report_once(tmp_path, failure):
    seen = await run(tmp_path, failure, WORKERS)
    assert seen["told_once"] == WORKERS, seen
    assert seen["owed_at_end"] == 0


@pytest.mark.parametrize("where", ["data-home", "home"])
@pytest.mark.asyncio
async def test_the_scenario_refuses_a_link_that_leads_out_of_the_test_folders(
    tmp_path, monkeypatch, where
):
    allowed, outside = tmp_path / "allowed", tmp_path / "outside"
    data_home, home = allowed / "data", allowed / "home"
    for folder in (data_home, home, outside):
        folder.mkdir(parents=True)
    monkeypatch.setenv("KIROCREW_HOME", str(data_home))
    monkeypatch.setattr(real_data_home, "permitted_roots", lambda: (allowed.resolve(),))
    link = data_home / "memory_stores" if where == "data-home" else home / "ws"
    make_dir_link(link, outside)
    with pytest.raises(RuntimeError, match="a test helper is about to write to"):
        await run(home, None, 1)


class _Slot:
    def __init__(self, key: str, *, mode: str = "", agent: str = "", created_by: str = ""):
        self.key = key
        self.mode = mode
        self.agent = agent
        self.executor = ""
        self.task = None
        self._queue: list = []
        self._turn_admission_reserved = False
        self._created_by = created_by
        self._lineage_minted = bool(created_by)
        self._reports_to_creator = False
        self.display_title = f"title of {key}"
        self.messages: list[dict] = []

    def mcp_report_payload(self) -> dict | None:
        return None

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()


class _State:
    def __init__(self, *slots: _Slot):
        self._slots = {s.key: s for s in slots}

    def get_slot(self, key: str):
        return self._slots.get(key)


@pytest.fixture
def dispatched(monkeypatch):
    calls: list[str] = []

    def dispatch(state, slot, prompt, **_kw):
        calls.append(prompt)
        return True

    monkeypatch.setattr(mate_welcome, "dispatch_hidden_turn", dispatch)
    wakes_reach_the_model(monkeypatch)
    monkeypatch.setattr(mate_welcome, "hidden_turn_language", lambda *a: "")
    monkeypatch.setattr(wakes, "page_line", lambda slug: "")
    monkeypatch.setattr(wakes, "board_line", lambda *a: "")
    return calls


async def _record_written() -> None:
    """The writer of the kept reports has nothing left to do."""
    await async_wait_until(
        lambda: all(t.get_name() != "mate-pending-writer-busy" for t in asyncio.all_tasks())
    )


async def _settle(state: _State) -> None:
    await _record_written()
    for task in list(getattr(state, "_mate_wake_tasks", {}).values()):
        await asyncio.wait_for(task, 30)
    await _record_written()


def _limit_row(reset_at: str) -> dict:
    return {
        "role": "error",
        "content": "limit",
        "meta": {"kind": USAGE_LIMIT_KIND, "reset_at": reset_at},
    }


def _refuse(state: _State, mate: _Slot, row: dict, *after: dict) -> None:
    """A usage limit ends *mate*'s turn as the chat runner does: the error card, stamped with
    the time it is written (``limit_continue``'s clock), the rows that land *after* it, the
    turn's end."""
    wakes.limited.note_limit_refusal(state, mate, row["meta"])
    written = datetime.fromtimestamp(limit_continue.time.time(), timezone.utc)
    mate.messages.append({"ts": written.isoformat(), **row} if "ts" not in row else row)
    mate.messages += after
    wakes.note_turn_end(state, mate, None)
    row["meta"] = {**row["meta"], "turn_end": True}  # as the turn's end marks its last row


@pytest.mark.parametrize(
    ("reset_at", "woken"),
    [("2999-01-01T00:00:00+00:00", 0), ("2020-01-01T00:00:00+00:00", 1)],
    ids=["reset-ahead", "reset-passed"],
)
@pytest.mark.asyncio
async def test_a_report_waits_only_while_the_limit_it_would_meet_has_not_reset(
    dispatched, reset_at, woken
):
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    mate.messages = [{"role": "user", "content": "Go."}, _limit_row(reset_at)]
    state = _State(mate, worker)

    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle(state)

    assert len(dispatched) == woken
    assert len(wakes._pending(state).get(mate.key, {})) == 1 - woken


@pytest.mark.parametrize(
    ("age_secs", "woken"),
    [(19 * 60, 0), (21 * 60, 1)],
    ids=["just-met", "window-over"],
)
@pytest.mark.asyncio
async def test_a_limit_with_no_known_reset_holds_a_report_for_a_bounded_window(
    dispatched, monkeypatch, age_secs, woken
):
    now = datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(limit_continue, "time", SimpleNamespace(time=now.timestamp))
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    met_at = (now - timedelta(seconds=age_secs)).isoformat()
    mate.messages = [{"role": "user", "content": "Go."}, {**_limit_row(""), "ts": met_at}]
    state = _State(mate, worker)

    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle(state)

    assert len(dispatched) == woken
    assert len(wakes._pending(state).get(mate.key, {})) == 1 - woken


@pytest.mark.parametrize(
    "earlier",
    [[], [_limit_row("2999-01-01T00:00:00+00:00")]],
    ids=["another-chat-met-the-limit", "answered-since-its-own-limit"],
)
@pytest.mark.asyncio
async def test_a_limit_hold_the_bots_chat_does_not_show_keeps_no_report(dispatched, earlier):
    usage_limit_pause.note_hold(10**12)
    assert usage_limit_pause.hold_in_force()
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    mate.messages = [
        *earlier,
        {"role": "user", "content": "Go."},
        {"role": "assistant", "content": "Done."},
    ]
    state = _State(mate, worker)

    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle(state)

    assert len(dispatched) == 1
    assert not wakes._pending(state).get(mate.key)


@pytest.mark.asyncio
async def test_a_newer_report_from_the_same_worker_is_the_one_owed_again(dispatched):
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    state = _State(mate, worker)
    wakes.note_turn_end(state, worker, "first")
    await _settle(state)
    assert len(dispatched) == 1
    # The worker ends another turn while the wake runs; then the limit refuses the wake.
    wakes._record_report(state, mate.key, worker.key, worker.display_title, "second")
    _refuse(state, mate, _limit_row("2999-01-01T00:00:00+00:00"))
    await _settle(state)

    (entry,) = wakes._pending(state)[mate.key].values()
    assert (entry["reply"], entry["turns"]) == ("second", 2)
    assert len(dispatched) == 1


@pytest.mark.asyncio
async def test_a_wake_that_ends_quietly_after_an_older_limit_reset_is_not_sent_again(dispatched):
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    mate.messages = [{"role": "user", "content": "Go."}, _limit_row("2020-01-01T00:00:00+00:00")]
    state = _State(mate, worker)
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle(state)
    assert len(dispatched) == 1
    # The wake ends on nothing_to_do: a tool row, which the limit-row walk steps past.
    mate.messages.append({"role": "tool", "content": "nothing_to_do", "meta": {}})
    wakes.note_turn_end(state, mate, "", quiet_end=True)
    await _settle(state)

    assert len(dispatched) == 1
    assert not wakes._pending(state).get(mate.key)


@pytest.mark.asyncio
async def test_a_refused_wake_is_owed_again_when_the_full_window_drops_its_oldest_row(dispatched):
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    mate.messages = [{"role": "user", "content": "Go."}, _limit_row("2020-01-01T00:00:00+00:00")]
    state = _State(mate, worker)
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle(state)
    assert len(dispatched) == 1
    # The window is full: the wake's own limit row pushes the oldest row out.
    del mate.messages[0]
    _refuse(state, mate, _limit_row("2999-01-01T00:00:00+00:00"))
    await _settle(state)

    assert len(wakes._pending(state)[mate.key]) == 1
    assert len(dispatched) == 1


@pytest.mark.parametrize(
    "answer",
    [{"role": "assistant", "content": "Noted."}, {"role": "tool", "content": "read", "meta": {}}],
    ids=["replied", "ran-a-tool"],
)
@pytest.mark.asyncio
async def test_reports_the_bot_began_to_answer_are_not_sent_again(dispatched, answer):
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    mate.messages = [{"role": "assistant", "content": "Earlier turn."}]
    state = _State(mate, worker)
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle(state)
    assert len(dispatched) == 1
    # A later request of the same turn meets the limit.
    mate.messages.append(answer)
    _refuse(state, mate, _limit_row("2020-01-01T00:00:00+00:00"))
    await _settle(state)

    assert len(dispatched) == 1
    assert not wakes._pending(state).get(mate.key)


@pytest.mark.parametrize(
    "row",
    [
        {"role": "assistant", "content": "Compacted.", "meta": {"kind": "compaction"}},
        {"role": "assistant", "content": "Done.", "meta": {"kind": TASKRUNNER_NOTICE_KIND}},
        {
            "role": "assistant",
            "content": "[Workflow completion event]\nWorkflow `nightly` (wf_1) → **finished**",
            "meta": {"kind": "workflow_result"},
        },
        {
            "role": "assistant",
            "content": f"{SUBAGENT_COMPLETION_PREFIX}\nAgent `a1` completed",
            "meta": {SUBAGENT_COMPLETION_META_KEY: {"kind": "single", "agentId": "a1"}},
        },
        {"role": "assistant", "content": "\u200b", "meta": {}},
    ],
    ids=["compaction", "task-runner", "workflow", "sub-agent", "empty-reply"],
)
@pytest.mark.asyncio
async def test_a_notice_in_a_refused_wake_is_not_an_answer(dispatched, row):
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    mate.messages = [{"role": "assistant", "content": "Earlier turn."}]
    state = _State(mate, worker)
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle(state)
    assert len(dispatched) == 1
    mate.messages.append(row)
    _refuse(state, mate, _limit_row("2999-01-01T00:00:00+00:00"))
    await _settle(state)

    assert len(wakes._pending(state)[mate.key]) == 1


@pytest.mark.asyncio
async def test_a_refused_wake_is_owed_again_when_the_row_it_started_after_is_gone(dispatched):
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    mate.messages = [
        {"role": "assistant", "content": "Earlier."},
        {"role": "chunk", "content": "x"},
    ]
    state = _State(mate, worker)
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle(state)
    assert len(dispatched) == 1
    del mate.messages[-1]
    _refuse(state, mate, _limit_row("2999-01-01T00:00:00+00:00"))
    await _settle(state)

    assert len(wakes._pending(state)[mate.key]) == 1


@pytest.mark.asyncio
async def test_a_limit_met_while_the_flush_reads_the_dashboard_holds_the_report(
    dispatched, monkeypatch
):
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    state = _State(mate, worker)

    def page_line(_slug: str) -> str:
        mate.messages.append(_limit_row("2999-01-01T00:00:00+00:00"))
        return ""

    monkeypatch.setattr(wakes, "page_line", page_line)
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle(state)

    assert mate.messages
    assert not dispatched
    assert len(wakes._pending(state)[mate.key]) == 1


_COMPLETION_ROWS = [
    {
        "role": "assistant",
        "content": "[Workflow completion event]\nWorkflow `nightly` (wf_1) → **finished**",
        "meta": {"kind": "workflow_result"},
    },
    {
        "role": "assistant",
        "content": f"{SUBAGENT_COMPLETION_PREFIX}\nAgent `a1` completed",
        "meta": {SUBAGENT_COMPLETION_META_KEY: {"kind": "single", "agentId": "a1"}},
    },
]


@pytest.mark.parametrize("row", _COMPLETION_ROWS, ids=["workflow", "sub-agent"])
@pytest.mark.asyncio
async def test_a_reply_worded_like_a_completion_is_still_an_answer(dispatched, row):
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    state = _State(mate, worker)
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle(state)
    # The Bot's own words, so without the tag the gateway puts on its rows.
    mate.messages.append({"role": "assistant", "content": row["content"], "meta": {}})
    _refuse(state, mate, _limit_row("2020-01-01T00:00:00+00:00"))
    await _settle(state)
    mate.messages.append({"role": "user", "content": "Hi."})
    wakes.note_turn_end(state, mate, "Hi.")
    await _settle(state)

    assert sum("WORKER-RESULT-1." in prompt for prompt in dispatched) == 1


@pytest.mark.parametrize("row", _COMPLETION_ROWS, ids=["workflow", "sub-agent"])
@pytest.mark.asyncio
async def test_a_completion_row_after_the_limit_does_not_hide_it(dispatched, row):
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    mate.messages = [{"role": "assistant", "content": "Earlier turn."}]
    state = _State(mate, worker)
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle(state)
    assert len(dispatched) == 1
    # The row lands between the refusal and the end of the wake's turn.
    _refuse(state, mate, _limit_row("2999-01-01T00:00:00+00:00"), row)
    await _settle(state)

    assert len(wakes._pending(state).get(mate.key, {})) == 1
    assert len(dispatched) == 1


@pytest.mark.parametrize("row", _COMPLETION_ROWS, ids=["workflow", "sub-agent"])
@pytest.mark.asyncio
async def test_a_completion_row_after_the_limit_starts_no_wake_into_it(dispatched, row):
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    mate.messages = [_limit_row("2999-01-01T00:00:00+00:00"), row]
    state = _State(mate, worker)
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle(state)

    assert not dispatched
    assert len(wakes._pending(state)[mate.key]) == 1


@pytest.mark.parametrize("row", _COMPLETION_ROWS, ids=["workflow", "sub-agent"])
@pytest.mark.asyncio
async def test_a_reply_worded_like_a_completion_ends_the_hold(dispatched, row):
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    reply = {"role": "assistant", "content": row["content"], "meta": {}}
    mate.messages = [_limit_row("2999-01-01T00:00:00+00:00"), reply]
    state = _State(mate, worker)
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle(state)

    assert len(dispatched) == 1
    assert not wakes._pending(state).get(mate.key)


@pytest.mark.asyncio
async def test_a_stored_row_whose_meta_is_no_mapping_does_not_keep_a_report_back(dispatched):
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    mate.messages = [{"role": "assistant", "content": "odd", "meta": "not-a-dict"}]
    state = _State(mate, worker)
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle(state)

    assert len(dispatched) == 1
    assert not wakes._pending(state).get(mate.key)


@pytest.mark.parametrize("row", _COMPLETION_ROWS, ids=["workflow", "sub-agent"])
def test_a_person_pasting_a_completion_after_the_limit_moves_the_chat_on(row):
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    pasted = {"role": "user", "content": row["content"], "meta": {}}
    mate.messages = [_limit_row("2999-01-01T00:00:00+00:00"), pasted]
    assert not wakes.limited._limit_holds(mate)


@pytest.mark.asyncio
async def test_a_wake_that_failed_for_good_leaves_no_report_for_a_later_limit(dispatched):
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    state = _State(mate, worker)
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle(state)
    mate.messages.append({"role": "error", "content": "gave up", "meta": {}})
    wakes.note_turn_end(state, mate, None)
    # A person's own message, not the wake, meets the limit.
    mate.messages.append({"role": "user", "content": "Hi."})
    _refuse(state, mate, _limit_row("2999-01-01T00:00:00+00:00"))
    await _settle(state)

    assert len(dispatched) == 1
    assert not wakes._pending(state).get(mate.key)


@pytest.mark.parametrize(
    ("told_before", "named"),
    [(False, [True, True]), (True, [True, False, False])],
    ids=["first-named-by-the-refused-wake", "named-by-an-earlier-delivered-wake"],
)
@pytest.mark.asyncio
async def test_a_report_sent_again_names_the_sign_in_only_the_refused_wake_named(
    dispatched, monkeypatch, told_before, named
):
    now = datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc)
    clock = SimpleNamespace(time=now.timestamp)
    monkeypatch.setattr(limit_continue, "time", clock)
    _sign_in_setup(monkeypatch)
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    worker.mcp_report_payload = lambda: dict(_WAITING)
    state = _State(mate, worker)
    if told_before:
        wakes.note_turn_end(state, worker, "Blocked on notion.")
        await _settle(state)
        mate.messages.append({"role": "assistant", "content": "Asked the owner to sign in."})
        wakes.note_turn_end(state, mate, None)
    wakes.note_turn_end(state, worker, "Still blocked on notion.")
    await _settle(state)
    # The limit refuses this wake; its reset has passed when the turn ends.
    _refuse(state, mate, _limit_row("2020-01-01T00:00:00+00:00"))
    await _settle(state)
    clock.time = (now + timedelta(minutes=21)).timestamp
    wakes.note_turn_end(state, mate, None)
    await _settle(state)

    assert [_SIGN_IN in prompt for prompt in dispatched] == named
    assert "Still blocked on notion." in dispatched[-1]


async def _settle_all(state: _State) -> None:
    """Every flush, and every turn a flush started, has ended."""
    await _record_written()
    while tasks := list(getattr(state, "_mate_wake_tasks", {}).values()):
        await asyncio.wait_for(asyncio.wait(tasks), 30)
        ended = asyncio.get_running_loop().create_future()
        asyncio.get_running_loop().call_soon(ended.set_result, None)
        await ended
        await _record_written()


def _capture_timers(monkeypatch) -> list:
    """The delayed calls the report flush makes, as ``(delay, fire)``; none runs by itself."""
    loop, made = asyncio.get_running_loop(), []
    real_call_later = loop.call_later

    def call_later(delay, callback, *args, **kw):
        if callback.__module__ not in (wakes.__name__, "kiro_crew.dashboard.mate_limited_reports"):
            return real_call_later(delay, callback, *args, **kw)
        entry = (delay, lambda: callback(*args))
        made.append(entry)
        return SimpleNamespace(cancel=lambda: made.remove(entry) if entry in made else None)

    monkeypatch.setattr(loop, "call_later", call_later)
    return made


@pytest.mark.parametrize("app_wake", [False, True], ids=["report-alone", "app-wake-behind"])
@pytest.mark.parametrize("reset_at", ["2020-01-01T00:00:00+00:00", ""], ids=["past", "none"])
@pytest.mark.asyncio
async def test_a_wake_refused_with_no_reset_ahead_starts_no_turn_by_itself(
    monkeypatch, dispatched, reset_at, app_wake
):
    """Nothing sets a timer to send the owed report again: it waits the refusing row's 20
    minutes, then goes out at the next turn end or report."""
    monkeypatch.setattr("kiro_crew.dashboard.app_bot_wake.still_granted", lambda _s, w: w)
    monkeypatch.setattr("kiro_crew.dashboard.app_bot_wake.left_chat", lambda *_a: False)
    now = datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc)
    clock = SimpleNamespace(time=now.timestamp)
    monkeypatch.setattr(limit_continue, "time", clock)
    timers = _capture_timers(monkeypatch)
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    state = _State(mate, worker)
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)
    _refuse(state, mate, _limit_row(reset_at))
    await _settle_all(state)
    if app_wake:  # it waits behind the held report
        wakes.app_wakes(state).setdefault(mate.key, {}).setdefault("mail", []).append("mail-1")
        wakes.schedule_flush(state, mate.key)
        await _settle_all(state)
    wakes.note_turn_end(state, worker, "WORKER-RESULT-2.")  # within the hold
    await _settle_all(state)

    assert (len(dispatched), timers) == (1, []), "a turn started by itself, or is set to"
    assert [m["role"] for m in mate.messages].count("error") == 1
    clock.time = (now + timedelta(minutes=21)).timestamp
    await _settle_all(state)
    assert len(dispatched) == 1
    wakes.note_turn_end(state, worker, "WORKER-RESULT-3.")
    await _settle_all(state)
    assert len(dispatched) == 2 and "WORKER-RESULT-3." in dispatched[1]


@pytest.mark.asyncio
async def test_a_turn_that_gets_past_the_limit_delivers_the_report(dispatched):
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    state = _State(mate, worker)
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)
    _refuse(state, mate, _limit_row("2020-01-01T00:00:00+00:00"))
    await _settle_all(state)
    assert len(dispatched) == 1

    mate.messages += [{"role": "user", "content": "Hi."}, {"role": "assistant", "content": "Hi."}]
    wakes.note_turn_end(state, mate, "Hi.")
    await _settle_all(state)

    assert len(dispatched) == 2


@pytest.mark.asyncio
async def test_a_refused_wake_whose_reset_is_ahead_starts_no_timer(monkeypatch, dispatched):
    timers = _capture_timers(monkeypatch)
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    state = _State(mate, worker)
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)
    _refuse(state, mate, _limit_row("2999-01-01T00:00:00+00:00"))
    await _settle_all(state)

    assert len(dispatched) == 1
    assert len(wakes._pending(state)[mate.key]) == 1
    assert not timers


@pytest.mark.parametrize("start_row_gone", [False, True])
@pytest.mark.asyncio
async def test_a_message_sent_right_after_the_refusal_does_not_lose_the_report(
    dispatched, start_row_gone
):
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    mate.messages = [{"role": "system", "content": "note"}]
    state = _State(mate, worker)
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)
    if start_row_gone:
        mate.messages.clear()
    # The person's message is written to the chat before the refused turn's tail runs.
    _refuse(state, mate, _limit_row(""), {"role": "user", "content": "Any news?"})
    await _settle_all(state)
    assert len(dispatched) == 1, "the refused turn's own end sends nothing"
    mate.messages.append({"role": "assistant", "content": "Checking."})
    wakes.note_turn_end(state, mate, "Checking.")  # the person's turn ends
    await _settle_all(state)

    assert len(dispatched) == 2
    assert "WORKER-RESULT-1." in dispatched[1]


@pytest.mark.asyncio
async def test_a_close_refused_while_the_reset_is_ahead_starts_no_timer(monkeypatch, dispatched):
    now = datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc)
    clock = SimpleNamespace(time=now.timestamp)
    monkeypatch.setattr(limit_continue, "time", clock)
    timers = _capture_timers(monkeypatch)
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    state = _State(mate, worker)
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)
    mate.is_closing = True
    _refuse(state, mate, _limit_row((now + timedelta(seconds=30)).isoformat()))
    await _settle_all(state)
    mate.is_closing = False  # the close was refused
    assert (len(dispatched), len(wakes._pending(state)[mate.key])) == (1, 1)
    assert not timers

    # After the reset the next worker report takes the owed one along, with no delay.
    clock.time = (now + timedelta(seconds=31)).timestamp
    other = _Slot("chat-worker-2", agent="kirocrew-mate-worker", created_by=mate.key)
    state._slots[other.key] = other
    wakes.note_turn_end(state, other, "WORKER-RESULT-2.")
    await _settle_all(state)
    assert not timers
    assert len(dispatched) == 2
    assert "WORKER-RESULT-1." in dispatched[1] and "WORKER-RESULT-2." in dispatched[1]


async def _reopened(
    state: _State, dispatched: list[str], workers: tuple[int, int] = (1, 2)
) -> tuple[_Slot, _Slot]:
    """A Bot's chat closed and opened again while its report wake still runs: that chat, and
    the new one under its key, whose own wake carries a second report, by default from
    another worker."""
    old, new = (
        _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas") for _ in range(2)
    )
    for n, bot in ((1, old), (2, new)):
        worker = _Slot(
            f"chat-worker-{workers[n - 1]}", agent="kirocrew-mate-worker", created_by=bot.key
        )
        state._slots |= {bot.key: bot, worker.key: worker}
        wakes.note_turn_end(state, worker, f"WORKER-RESULT-{n}.")
        await _settle_all(state)
        assert f"WORKER-RESULT-{n}." in dispatched[n - 1]
    return old, new


@pytest.mark.parametrize(
    "old_ends", ["before-the-refusal", "during-the-refused-turn", "after-the-refused-turn"]
)
@pytest.mark.asyncio
async def test_a_closed_chats_late_turn_end_leaves_the_new_chats_reports_alone(
    monkeypatch, dispatched, old_ends
):
    now = datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc)
    clock = SimpleNamespace(time=now.timestamp)
    monkeypatch.setattr(limit_continue, "time", clock)
    state = _State()
    old, new = await _reopened(state, dispatched)
    row = {**_limit_row(""), "ts": now.isoformat()}
    if old_ends == "before-the-refusal":
        wakes.note_turn_end(state, old, "")
    wakes.limited.note_limit_refusal(state, new, row["meta"])
    new.messages.append(row)
    if old_ends == "during-the-refused-turn":
        wakes.note_turn_end(state, old, "")
    assert not wakes._pending(state).get(new.key), "the old chat's end took the new one's report"
    wakes.note_turn_end(state, new, "")
    await _settle_all(state)
    if old_ends == "after-the-refused-turn":
        wakes.note_turn_end(state, old, "")
        await _settle_all(state)
    assert list(wakes._pending(state).get(new.key, {})) == ["chat-worker-2"], "the report is lost"
    clock.time = (now + timedelta(minutes=21)).timestamp
    wakes.note_turn_end(state, new, "")
    await _settle_all(state)

    assert ["WORKER-RESULT-2." in prompt for prompt in dispatched] == [False, True, True]


@pytest.mark.asyncio
async def test_a_closed_chats_refused_report_reaches_the_chat_opened_again(dispatched):
    state = _State()
    old, new = await _reopened(state, dispatched)
    _refuse(state, old, _limit_row(""))
    await _settle_all(state)
    new.messages.append({"role": "assistant", "content": "Noted."})
    wakes.note_turn_end(state, new, "Noted.")
    await _settle_all(state)

    assert ["WORKER-RESULT-1." in prompt for prompt in dispatched] == [True, False, True]


@pytest.mark.parametrize("old_ends_first", [True, False], ids=["old-first", "new-first"])
@pytest.mark.asyncio
async def test_the_later_of_two_refused_reports_from_one_worker_is_the_one_owed(
    monkeypatch, dispatched, old_ends_first
):
    _capture_timers(monkeypatch)
    state = _State()
    old, new = await _reopened(state, dispatched, workers=(1, 1))
    for bot in (old, new) if old_ends_first else (new, old):
        _refuse(state, bot, _limit_row(""))

    owed = wakes._pending(state)[new.key]["chat-worker-1"]
    assert owed["reply"] == "WORKER-RESULT-2.", "the later report is lost"
    assert owed["turns"] == 2


@pytest.mark.asyncio
async def test_a_turn_that_only_ran_a_tool_ends_the_hold_of_a_limit_with_no_reset(dispatched):
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    state = _State(mate, worker)
    met_at = datetime.now(timezone.utc).isoformat()
    # The limit was met just now, then a turn reached the model and ended with no words.
    mate.messages = [{**_limit_row(""), "ts": met_at}, {"role": "tool", "content": "ls"}]
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)
    assert len(dispatched) == 1


@pytest.mark.asyncio
async def test_a_quiet_wake_is_not_sent_again_for_a_limit_before_a_persons_message(dispatched):
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    state = _State(mate, worker)
    old = [_limit_row("2020-01-01T00:00:00+00:00"), {"role": "user", "content": "Any news?"}]
    mate.messages = [*old, {"role": "system", "content": "note"}]
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)
    assert len(dispatched) == 1

    mate.messages = old  # the row the wake started after left the window; the wake wrote none
    wakes.note_turn_end(state, mate, None)
    await _settle_all(state)
    assert len(dispatched) == 1
    assert not wakes._pending(state).get(mate.key)


@pytest.mark.parametrize("newer_ends", ["running", "answered"])
@pytest.mark.asyncio
async def test_an_older_report_refused_late_never_follows_the_newer_one(
    monkeypatch, dispatched, newer_ends
):
    _capture_timers(monkeypatch)
    state = _State()
    old, new = await _reopened(state, dispatched, workers=(1, 1))
    if newer_ends == "answered":
        new.messages.append({"role": "assistant", "content": "Noted."})
        wakes.note_turn_end(state, new, "Noted.")
        await _settle_all(state)
    _refuse(state, old, _limit_row(""))
    if newer_ends == "running":
        new.messages.append({"role": "assistant", "content": "Noted."})
        wakes.note_turn_end(state, new, "Noted.")
    await _settle_all(state)

    assert ["WORKER-RESULT-1." in prompt for prompt in dispatched] == [True, False]
    assert not wakes._pending(state).get(new.key)


@pytest.mark.parametrize("close", [False, True], ids=["open", "close-refused"])
@pytest.mark.asyncio
async def test_a_queued_message_that_meets_the_limit_keeps_the_report_held(
    monkeypatch, dispatched, close
):
    now = datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc)
    clock = SimpleNamespace(time=now.timestamp)
    monkeypatch.setattr(limit_continue, "time", clock)
    timers = _capture_timers(monkeypatch)
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    state = _State(mate, worker)
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)
    # The queued message's turn runs before the flush that the refused wake's end scheduled.
    _refuse(state, mate, _limit_row(""))
    card = {**_limit_row(""), "ts": now.isoformat()}
    mate.messages += [{"role": "user", "content": "Any news?"}, card]
    mate.is_closing = close
    wakes.note_turn_end(state, mate, None)
    await _settle_all(state)
    mate.is_closing = False
    assert (len(dispatched), len(wakes._pending(state)[mate.key]), timers) == (1, 1, [])

    # That card's own 20-minute hold is over.
    clock.time = (now + timedelta(minutes=21)).timestamp
    wakes.note_turn_end(state, mate, None)
    await _settle_all(state)
    assert len(dispatched) == 2


@pytest.mark.parametrize("reset_in", [600, 7200, None], ids=["soon", "later", "no-reset"])
@pytest.mark.asyncio
async def test_app_refs_behind_a_held_report_wait_for_the_next_ask_after_the_hold(
    monkeypatch, dispatched, reset_in
):
    """Refs held with the report, and a flush nobody asked for (as the 30-second look-again
    is), send nothing at the reset or after it; the turn end after the hold sends the report,
    then the app's refs. An app's wake request is an ask (test_worker_report_usage_limit_wakes)."""
    monkeypatch.setattr("kiro_crew.dashboard.app_bot_wake.still_granted", lambda _s, w: w)
    monkeypatch.setattr("kiro_crew.dashboard.app_bot_wake.left_chat", lambda *_a: False)
    now = datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc)
    clock = SimpleNamespace(time=now.timestamp)
    monkeypatch.setattr(limit_continue, "time", clock)
    timers = _capture_timers(monkeypatch)
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    state = _State(mate, worker)
    reset_at = "" if reset_in is None else (now + timedelta(seconds=reset_in)).isoformat()
    mate.messages = [
        {"role": "user", "content": "Go."},
        {**_limit_row(reset_at), "ts": now.isoformat()},
    ]
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)
    for ref in ("mail-1", "mail-2"):
        wakes.app_wakes(state).setdefault(mate.key, {}).setdefault("mail", []).append(ref)
        wakes.schedule_flush(state, mate.key)
        await _settle_all(state)
    assert (dispatched, timers) == ([], [])

    clock.time = (now + timedelta(seconds=(reset_in or 1200) + 60)).timestamp
    wakes.app_wakes(state)[mate.key]["mail"].append("mail-3")
    wakes.schedule_flush(state, mate.key)
    await _settle_all(state)
    assert (dispatched, timers) == ([], [])

    wakes.note_turn_end(state, mate, None)
    await _settle_all(state)
    assert len(dispatched) == 1 and "WORKER-RESULT-1." in dispatched[0]
    mate.messages.append({"role": "assistant", "content": "Noted."})
    wakes.note_turn_end(state, mate, "Noted.")
    await _settle_all(state)
    assert len(dispatched) == 2 and all(f"mail-{n}" in dispatched[1] for n in (1, 2, 3))


@pytest.mark.asyncio
async def test_a_chat_opened_again_tells_the_bot_every_turn_end_of_a_worker_it_takes_over(
    dispatched,
):
    """The closed chat's wake still carries the worker's older report: the new wake counts it."""
    await _reopened(_State(), dispatched, workers=(1, 1))

    assert crewmate_prompts.fill("worker_report.ended_many", turns=2) in dispatched[1]


@pytest.mark.parametrize("room", [False, True], ids=["record-full", "room-left"])
@pytest.mark.asyncio
async def test_a_turn_count_merged_into_a_batch_that_comes_back_keeps_the_record_writable(
    monkeypatch, dispatched, room
):
    """A closed chat's refused wake adds its turn ends to the new chat's batch while that
    batch's removal is written, and a Stop then returns the batch: the record it is
    written back to must still fit, as the batch's admitted copy did."""
    from kiro_crew.dashboard import mate_pending_reports as store
    from kiro_crew.dashboard import mate_pending_writer

    old, new = (
        _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas") for _ in range(2)
    )
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=old.key)
    state = _State(old, worker)
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)
    assert "WORKER-RESULT-1." in dispatched[0]
    state._slots[new.key] = new
    if not room:
        # The record holds one turn end per report, no more: the merged count does not fit.
        real_fits = store.fits
        monkeypatch.setattr(
            store,
            "fits",
            lambda pending: real_fits(pending)
            and all(
                entry["turns"] < 2 for workers in pending.values() for entry in workers.values()
            ),
        )
    shielded, writes = wakes._shielded, []

    async def refused_then_stopped(work):
        writes.append(work)
        if len(writes) > 1:
            return await shielded(work)
        row = _limit_row("")
        if not wakes.limited.note_limit_refusal(state, old, row["meta"]):
            old.messages.append(row)
        wakes.note_turn_end(state, old, "")
        result, _cancelled = await shielded(work)
        return result, True

    monkeypatch.setattr(wakes, "_shielded", refused_then_stopped)
    wakes.note_turn_end(state, worker, "WORKER-RESULT-2.")
    await _settle_all(state)

    held = wakes._pending(state)[new.key]["chat-worker-1"]
    assert held["turns"] == 2
    kept = mate_pending_writer._copy(wakes._pending(state))
    assert store.fits(kept)
    assert kept[new.key]["chat-worker-1"]["turns"] == (2 if room else 1)


@pytest.mark.asyncio
async def test_a_thread_with_a_new_report_reads_its_rows_off_the_loop_first(dispatched):
    """The limit checks read the thread's rows, which a thread built at a start has not read:
    the report's ask reads the tail read with it, and the flush reads the rest off the loop."""
    inline: list[str] = []

    class _Restored(_Slot):
        window_pending = True

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._lazy_window = SimpleNamespace(read=lambda _slot: ([*self._tail],))
            self._tail = [{"role": "assistant", "content": "Earlier."}]

        def __getattribute__(self, name):
            if name == "messages" and object.__getattribute__(self, "window_pending"):
                inline.append(name)
                self.load_window([*self._tail])
            return object.__getattribute__(self, name)

        def sidebar_messages(self):
            return self._tail

        def load_window(self, rows):
            self.window_pending = False
            self.messages = rows

    mate = _Restored("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    state = _State(mate, worker)
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)

    assert inline == [] and not mate.window_pending and len(dispatched) == 1
