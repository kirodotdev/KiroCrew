"""A worker's report survives a wake turn that a spent usage limit refused.

``mate_thread_wakes._flush`` takes a Bot's pending worker reports off before it starts
the wake turn that carries them. When the provider refuses that turn for a spent usage
limit, the reports stay owed and reach the Bot once the limit has reset, and no wake
is sent into the limit again meanwhile.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from test_mate_thread_wakes import _SIGN_IN, _WAITING, _sign_in_setup
from wake_scenario import run

from kiro_crew import members as members_mod
from kiro_crew import usage_limit_pause
from kiro_crew.constants import SUBAGENT_COMPLETION_META_KEY, SUBAGENT_COMPLETION_PREFIX
from kiro_crew.dashboard import limit_continue
from kiro_crew.dashboard import mate_thread_wakes as wakes
from kiro_crew.dashboard import mate_welcome
from kiro_crew.dashboard.chat_utils import USAGE_LIMIT_KIND
from kiro_crew.dashboard.system_notices import TASKRUNNER_NOTICE_KIND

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
    monkeypatch.setattr(mate_welcome, "hidden_turn_language", lambda *a: "")
    monkeypatch.setattr(wakes, "page_line", lambda slug: "")
    monkeypatch.setattr(wakes, "board_line", lambda *a: "")
    return calls


async def _settle(state: _State) -> None:
    for task in list(getattr(state, "_mate_wake_tasks", {}).values()):
        await asyncio.wait_for(task, 30)


def _limit_row(reset_at: str) -> dict:
    return {
        "role": "error",
        "content": "limit",
        "meta": {"kind": USAGE_LIMIT_KIND, "reset_at": reset_at},
    }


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
    [(60, 0), (usage_limit_pause._LIMIT_MET_SECS + 60, 1)],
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
    mate.messages = [_limit_row("2999-01-01T00:00:00+00:00")]
    wakes.note_turn_end(state, mate, None)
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
    mate.messages.append(_limit_row("2999-01-01T00:00:00+00:00"))
    wakes.note_turn_end(state, mate, None)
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
    mate.messages += [answer, _limit_row("2020-01-01T00:00:00+00:00")]
    wakes.note_turn_end(state, mate, None)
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
    mate.messages += [row, _limit_row("2999-01-01T00:00:00+00:00")]
    wakes.note_turn_end(state, mate, None)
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
    mate.messages[-1] = _limit_row("2999-01-01T00:00:00+00:00")
    wakes.note_turn_end(state, mate, None)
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
async def test_a_completion_row_after_the_limit_does_not_hide_it(dispatched, row):
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    mate.messages = [{"role": "assistant", "content": "Earlier turn."}]
    state = _State(mate, worker)
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle(state)
    assert len(dispatched) == 1
    # The row lands between the refusal and the end of the wake's turn.
    mate.messages += [_limit_row("2999-01-01T00:00:00+00:00"), row]
    wakes.note_turn_end(state, mate, None)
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
def test_a_person_pasting_a_completion_after_the_limit_moves_the_chat_on(row):
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    pasted = {"role": "user", "content": row["content"], "meta": {}}
    mate.messages = [_limit_row("2999-01-01T00:00:00+00:00"), pasted]
    assert not wakes._limit_holds(mate)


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
    mate.messages += [
        {"role": "user", "content": "Hi."},
        _limit_row("2999-01-01T00:00:00+00:00"),
    ]
    wakes.note_turn_end(state, mate, None)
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
    mate.messages.append(_limit_row("2020-01-01T00:00:00+00:00"))
    wakes.note_turn_end(state, mate, None)
    await _settle(state)

    assert [_SIGN_IN in prompt for prompt in dispatched] == named
    assert "Still blocked on notion." in dispatched[-1]
