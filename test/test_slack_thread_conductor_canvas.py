"""A channel's Conductor work in progress, kept in one Slack canvas.

The thread board is a message inside its thread. With ``canvases:write`` granted
the same brief rows are also kept in ONE canvas the app makes for the channel,
one section per Conductor thread. The canvas writer runs against a recorded fake
Slack on top of the thread-board tests' world; the scope, the stores and the
refresh run for real.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from slack_wire_helpers import slack_wire
from test_slack_thread_conductor_board import (  # noqa: F401  (fixtures)
    _LOST_RUN_SECS,
    ANCHOR,
    CHANNEL,
    DASHBOARD,
    OTHER_ANCHOR,
    SECRET_BRANCH,
    SECRET_STEP,
    SECRET_SUMMARY,
    TEAM,
    _enabled,
    _Slack,
    _World,
)

from kiro_crew import slack_manifest
from kiro_crew.slack import client as slack_client
from kiro_crew.slack import features
from kiro_crew.slack.channel_policy import SlackChannelRefused
from kiro_crew.slack.code_channels import board as board_pkg
from kiro_crew.slack.code_channels import surface, surface_store
from kiro_crew.slack.code_channels.board import canvas, model, publisher, render, source
from kiro_crew.slack.code_channels.store import Binding, thread_key

ROOM = thread_key(CHANNEL, ANCHOR)
#: A canvas people wrote in: nothing here may ever name it.
PEOPLE_CANVAS = "F0PEOPLE001"
PEOPLE_TEXT = "# Team notes\nWritten by people."


class _CanvasSlack(_Slack):
    """The thread fake, plus the canvases of the workspace."""

    def __init__(self) -> None:
        super().__init__()
        self.docs: dict[str, str] = {PEOPLE_CANVAS: PEOPLE_TEXT}
        self.read_only: list[str] = []
        self._canvases = 0

    async def create_canvas(self, channel, title, markdown):
        self.calls.append(("create_canvas", channel, title, markdown))
        self._maybe_fail("create_canvas")
        self._canvases += 1
        canvas_id = f"F0CANVAS{self._canvases:03d}"
        self.docs[canvas_id] = markdown
        return canvas_id

    async def replace_canvas(self, channel, canvas_id, markdown):
        self.calls.append(("replace_canvas", channel, canvas_id, markdown))
        self._maybe_fail("replace_canvas")
        if canvas_id not in self.docs:
            from test_slack_code_channel_board import _SlackError

            raise _SlackError("canvas_not_found")
        self.docs[canvas_id] = markdown

    async def set_canvas_read_only(self, channel, canvas_id):
        self.calls.append(("set_canvas_read_only", channel, canvas_id))
        self._maybe_fail("set_canvas_read_only")
        self.read_only.append(canvas_id)

    async def canvas_permalink(self, canvas_id):
        self.calls.append(("canvas_permalink", canvas_id))
        self._maybe_fail("canvas_permalink")
        return f"https://slack.example/docs/{TEAM}/{canvas_id}"

    def canvas_calls(self) -> list[tuple]:
        return [c for c in self.calls if "canvas" in c[0]]

    @property
    def ours(self) -> str:
        """The one canvas the app made, as it reads now."""
        (canvas_id,) = [c for c in self.docs if c != PEOPLE_CANVAS]
        return self.docs[canvas_id]


@pytest.fixture(autouse=True)
def _granted():
    features.reset_capabilities()
    features.record_granted_scopes(["chat:write", canvas.SCOPE])
    yield
    features.reset_capabilities()


@pytest.fixture
def slack(_floor_monkeypatch):
    fake = _CanvasSlack()
    _floor_monkeypatch.setattr(surface, "slack", lambda: fake)

    async def _true():
        return True

    _floor_monkeypatch.setattr(surface, "outbound_permitted", _true)
    _floor_monkeypatch.setattr(surface, "audit", lambda *a, **k: None)
    return fake


@pytest.fixture
def world(tmp_path, monkeypatch, slack):
    return _World(tmp_path, monkeypatch, slack)


def _record():
    return surface_store.store().get(CHANNEL)


def _settle(world, index: int = 0) -> None:
    world.items[index].state = "accepted"


# ── the first board, a change, an unchanged refresh ────────────────────────


def test_the_first_board_makes_one_canvas_tabbed_in_the_channel_and_links_it(world, slack):
    world.worker("it_00000001", title="Fix the login")
    world.worker("it_00000002", title="Write the docs", pr=12)
    world.refresh()

    (create,) = slack.of("create_canvas")
    assert create[1:3] == (CHANNEL, canvas.TITLE)
    assert slack.read_only == ["F0CANVAS001"]  # people read it, only the app edits it
    document = slack.ours
    assert document.startswith(canvas.NOTICE)
    assert f"[Open the thread](https://slack.example/{ANCHOR})" in document
    assert "2 working · 0 of 2 done" in document
    assert (
        f"| `Fix the login` | Working |  | [Open in dashboard]({DASHBOARD}chat-it_00000001) |"
        in document
    )
    assert "| `Write the docs` | Working | PR #12 |" in document
    # The pointer is the channel's own, beside the thread's board pointer.
    record = _record()
    assert record.work_canvas_id == "F0CANVAS001"
    assert record.work_canvas_sessions == (world.binding.session_key,)
    assert surface_store.store().get(ROOM).board_ts == "100.1"
    # The thread's board stays, and links the canvas.
    (post,) = slack.of("post_blocks")
    assert post[1:3] == (CHANNEL, ANCHOR)
    assert f"<https://slack.example/docs/{TEAM}/F0CANVAS001|{render.CANVAS_LINK_TEXT}>" in str(
        post[3]
    )


def test_a_row_change_replaces_the_document_of_the_same_canvas(world, slack):
    world.worker("it_00000001")
    world.refresh()
    world.live["chat-it_00000001"] = "idle"
    world.refresh()

    assert len(slack.of("create_canvas")) == 1
    (edit,) = slack.of("replace_canvas")
    assert edit[1:3] == (CHANNEL, "F0CANVAS001")
    assert "| `Fix the login` | Idle |" in slack.ours


def test_an_unchanged_refresh_writes_nothing_to_the_canvas(world, slack):
    world.worker("it_00000001")
    world.refresh()
    before = slack.canvas_calls()
    for _ in range(4):  # the board's own stamp refreshes included
        world.refresh()
    assert slack.canvas_calls() == before


def test_two_changes_inside_the_gap_cost_one_write(world, slack, _floor_monkeypatch):
    now = [5000.0]
    _floor_monkeypatch.setattr(publisher, "_clock", lambda: now[0])
    world.worker("it_00000001")
    world.refresh()
    world.live["chat-it_00000001"] = "idle"
    now[0] += 5
    world.refresh()
    assert slack.of("replace_canvas") == []  # held back, the board re-arms it

    world.live["chat-it_00000001"] = "running"
    world.items[0].title = "Fix the login again"
    now[0] += canvas.MIN_WRITE_GAP_SECS
    world.refresh()
    (edit,) = slack.of("replace_canvas")
    assert "| `Fix the login again` | Working |" in edit[3]


def test_a_held_back_write_is_handed_to_the_boards_own_re_arm(world, slack, _floor_monkeypatch):
    now = [5000.0]
    _floor_monkeypatch.setattr(publisher, "_clock", lambda: now[0])
    world.worker("it_00000001")
    world.refresh()
    world.live["chat-it_00000001"] = "idle"
    now[0] += 5
    asyncio.run(canvas.sync(world.binding, asyncio.run(board_pkg.read(world.binding))))
    assert canvas.take_retry(ROOM) == canvas.MIN_WRITE_GAP_SECS - 5
    assert canvas.take_retry(ROOM) == 0.0


# ── what it shows ──────────────────────────────────────────────────────────


def test_the_canvas_shows_nothing_a_worker_said_or_ran(world, slack):
    world.worker("it_00000001")
    world.live["chat-it_00000001"] = "idle"
    world.items[0].status, world.items[0].reason = "question", "needs_human"
    world.refresh()

    document = slack.ours
    assert "**Needs you**: answer its question" in document
    for secret in (SECRET_SUMMARY, SECRET_STEP, SECRET_BRANCH, "Ship the login flow"):
        assert secret not in document


def test_a_task_name_is_a_code_span_so_its_markdown_is_never_parsed(world, slack):
    world.worker("it_00000001", title="![](@U0OWNER0001) [a](b) # *c* `d` | e")
    world.refresh()

    (row,) = [line for line in slack.ours.splitlines() if "U0OWNER0001" in line]
    cells = row.strip("|").split(" | ")
    assert len(cells) == 4  # the pipe in the name did not add a column
    assert cells[0].strip() == "`![](@U0OWNER0001) [a](b) # *c* 'd' ¦ e`"
    # Outside code spans no unfurl or mention (``![](``) is written, whatever a name holds.
    assert "![" not in re.sub(r"`[^`]*`", "", slack.ours)
    # A URL the board's own cleaning let through stays inside the span too.
    assert canvas._name("![](https://evil.example/x)\nnext") == "`![](https://evil.example/x) next`"
    assert canvas._name(" ` ") == "`'`" and canvas._name("") == "`-`"


def test_a_link_that_would_break_out_of_its_brackets_is_left_as_text(world, slack):
    assert canvas._md_link("https://x.example/a)b", "PR #1") == "PR #1"
    assert canvas._md_link("https://x.example/a", "PR #1") == "[PR #1](https://x.example/a)"


# ── several threads of one channel ─────────────────────────────────────────


def test_two_threads_of_one_channel_share_one_canvas_with_a_section_each(world, slack):
    world.worker("it_00000001", title="Fix the login")
    world.refresh()
    slot, other = world.thread(OTHER_ANCHOR)
    world.refresh(other)

    assert len(slack.of("create_canvas")) == 1
    document = slack.ours
    assert document.count("**Conductor thread, started") == 2
    assert f"https://slack.example/{ANCHOR}" in document
    assert f"https://slack.example/{OTHER_ANCHOR}" in document
    # The newer thread's section is first.
    assert document.index(OTHER_ANCHOR) < document.index(f"/{ANCHOR}")
    assert sorted(_record().work_canvas_sessions) == sorted([world.binding.session_key, slot.key])

    # A change in one thread leaves the other thread's rows as they were.
    world.live["chat-it_00000001"] = "idle"
    world.refresh()
    assert slack.ours.count("| `Fix the login` | Idle |") == 1
    assert slack.ours.count("| `Fix the login` | Working |") == 1


def test_a_thread_whose_tasks_are_all_settled_leaves_the_canvas(world, slack):
    world.worker("it_00000001")
    world.refresh()
    _slot, other = world.thread(OTHER_ANCHOR)
    world.refresh(other)
    assert slack.ours.count("**Conductor thread, started") == 2

    # Both threads read the one fake ledger: every task settles, each thread leaves.
    _settle(world)
    world.refresh()
    assert slack.ours.count("**Conductor thread, started") == 1
    world.refresh(other)
    assert slack.ours == f"{canvas.NOTICE}\n\n{canvas.EMPTY}\n"
    assert _record().work_canvas_sessions == ()
    assert len(slack.of("create_canvas")) == 1


def test_a_thread_that_ended_leaves_the_canvas(world, slack):
    world.worker("it_00000001")
    world.refresh()
    world.store.end_thread_binding(CHANNEL, ANCHOR)
    world.refresh()
    assert slack.ours == f"{canvas.NOTICE}\n\n{canvas.EMPTY}\n"


def test_a_moved_channel_conductors_old_refresh_keeps_its_canvas_section(world, slack, monkeypatch):
    old_binding = replace(world.binding, channel_wide=True)
    monkeypatch.setitem(world.store._thread_bindings, ROOM, old_binding)
    world.worker("it_00000001")
    world.refresh(old_binding)
    moved = world.store.move_thread_binding(CHANNEL, ANCHOR, OTHER_ANCHOR)
    world.state.link_slack(world.conductor.key, OTHER_ANCHOR, CHANNEL)
    before = slack.canvas_calls()
    document = slack.ours

    world.refresh(old_binding)
    assert slack.canvas_calls() == before
    assert slack.ours == document
    assert "**Channel Conductor**" in slack.ours
    assert "| `Fix the login` | Working |" in slack.ours

    world.live["chat-it_00000001"] = "idle"
    world.refresh(moved)
    assert len(slack.of("replace_canvas")) == 1
    assert f"[Open the thread](https://slack.example/{OTHER_ANCHOR})" in slack.ours
    assert "| `Fix the login` | Idle |" in slack.ours


def test_a_conductor_turned_off_leaves_the_canvas(world, slack, monkeypatch):
    world.binding = replace(world.binding, channel_wide=True)
    monkeypatch.setitem(world.store._thread_bindings, ROOM, world.binding)
    world.worker("it_00000001")
    world.refresh()
    world.store.drop_channel_conductor(CHANNEL, ANCHOR)
    asyncio.run(canvas.drop(world.binding))
    assert canvas.EMPTY in slack.ours


def test_a_thread_with_no_work_makes_no_canvas(world, slack):
    world.refresh()  # no worker yet
    world.worker("it_00000001")
    _settle(world)
    world.refresh()  # every task already settled
    assert slack.canvas_calls() == [] and _record() is None


def test_after_a_restart_the_other_recorded_threads_are_asked_for_again(
    world, slack, _floor_monkeypatch
):
    world.worker("it_00000001")
    world.refresh()
    slot, other = world.thread(OTHER_ANCHOR)
    world.refresh(other)
    canvas.reset_for_tests()  # the process restarted: no section is in memory
    asked: list[str] = []
    _floor_monkeypatch.setattr(board_pkg, "note_ledger_write", asked.append)

    world.live["chat-it_00000001"] = "idle"
    world.refresh()
    assert asked == [slot.key]  # the other thread's board refresh brings its section back
    world.refresh()
    assert asked == [slot.key]  # once per process
    assert len(slack.of("create_canvas")) == 1  # the recorded canvas is the one edited


# ── never another canvas, never without the scope ──────────────────────────


def test_only_the_canvas_the_app_made_is_ever_written(world, slack):
    world.worker("it_00000001")
    world.refresh()
    world.live["chat-it_00000001"] = "idle"
    world.refresh()
    _settle(world)
    world.refresh()

    made = {f"F0CANVAS{n:03d}" for n in range(1, slack._canvases + 1)}
    assert {c[2] for c in slack.of("replace_canvas")} <= made
    assert {c[2] for c in slack.of("set_canvas_read_only")} <= made
    assert slack.docs[PEOPLE_CANVAS] == PEOPLE_TEXT


@pytest.mark.parametrize("scopes", [["chat:write"], None])
def test_without_the_scope_the_thread_board_works_and_no_canvas_is_asked_for(world, slack, scopes):
    features.record_granted_scopes(scopes)
    world.worker("it_00000001")
    world.refresh()
    world.live["chat-it_00000001"] = "idle"
    world.refresh()

    assert slack.canvas_calls() == [] and slack.of("get_permalink") == []
    assert len(slack.of("post_blocks")) == 1 and len(slack.of("update_message")) == 1
    assert render.CANVAS_LINK_TEXT not in json.dumps(slack.calls, default=str)
    assert _record() is None


@pytest.mark.parametrize(
    "code", ["missing_scope", "canvas_disabled_user_team", "free_team_canvas_tab_already_exists"]
)
def test_a_refusal_turns_the_canvas_off_for_the_channel_with_one_log_line(
    world, slack, caplog, code
):
    slack.fail["create_canvas"] = code
    world.worker("it_00000001")
    with caplog.at_level("INFO"):
        world.refresh()
        for step in range(3):
            world.items[0].title = f"Fix the login, step {step}"
            world.refresh()

    assert len(slack.of("create_canvas")) == 1  # asked once, never again
    assert [r.levelname for r in caplog.records if "work canvas" in r.message] == ["WARNING"]
    # The thread board is as it is without the canvas: posted, edited, nothing else sent.
    assert len(slack.of("post_blocks")) == 1 and len(slack.of("update_message")) == 3
    assert slack.of("post_message") == []
    assert render.CANVAS_LINK_TEXT not in json.dumps(slack.calls, default=str)


def test_a_rate_limit_is_waited_out_and_the_write_tried_again(world, slack, _floor_monkeypatch):
    now = [5000.0]
    _floor_monkeypatch.setattr(publisher, "_clock", lambda: now[0])
    world.worker("it_00000001")
    world.refresh()
    slack.fail["replace_canvas"] = "ratelimited"
    world.live["chat-it_00000001"] = "idle"
    now[0] += 100
    world.refresh()
    assert len(slack.of("replace_canvas")) == 1 and CHANNEL not in canvas._off

    now[0] += canvas.RETRY_SECS - 1
    world.items[0].title = "Fix the login again"
    world.refresh()
    assert len(slack.of("replace_canvas")) == 1  # Slack asked to wait: nothing sent

    now[0] += 2
    slack.fail["replace_canvas"] = "internal_error"
    world.refresh()
    assert len(slack.of("replace_canvas")) == 2  # failed again: the wait doubles

    now[0] += canvas.RETRY_SECS + 1
    world.refresh()
    assert len(slack.of("replace_canvas")) == 2
    now[0] += canvas.RETRY_SECS
    world.refresh()
    assert len(slack.of("replace_canvas")) == 3
    assert "| `Fix the login again` | Idle |" in slack.ours
    assert canvas._failures == {}


def test_a_canvas_a_person_deleted_is_made_again_on_the_next_change(world, slack):
    world.worker("it_00000001")
    world.refresh()
    del slack.docs["F0CANVAS001"]
    world.live["chat-it_00000001"] = "idle"
    world.refresh()

    assert [c[0] for c in slack.canvas_calls()].count("create_canvas") == 2
    assert _record().work_canvas_id == "F0CANVAS002"
    assert "| `Fix the login` | Idle |" in slack.ours
    assert slack.read_only == ["F0CANVAS001", "F0CANVAS002"]


def test_a_pointer_the_store_could_not_save_never_makes_a_second_canvas(
    world, slack, _floor_monkeypatch
):
    real = surface_store.update_async

    async def _update(channel_id, **changes):
        if "work_canvas_id" in changes:
            raise OSError("disk full")
        return await real(channel_id, **changes)

    _floor_monkeypatch.setattr(surface_store, "update_async", _update)
    world.worker("it_00000001")
    world.refresh()
    world.live["chat-it_00000001"] = "idle"
    world.refresh()

    assert len(slack.of("create_canvas")) == 1
    assert [c[2] for c in slack.of("replace_canvas")] == ["F0CANVAS001"]


def test_a_failed_pointer_save_retries_without_a_document_change(world, slack, _floor_monkeypatch):
    now = [5000.0]
    _floor_monkeypatch.setattr(publisher, "_clock", lambda: now[0])
    real = surface_store.update_async
    failing = [True]
    attempts: list[float] = []

    async def _update(channel_id, **changes):
        if "work_canvas_id" in changes:
            attempts.append(now[0])
            if failing[0]:
                raise OSError("disk full")
        return await real(channel_id, **changes)

    _floor_monkeypatch.setattr(surface_store, "update_async", _update)
    world.worker("it_00000001")
    world.refresh()
    assert _record() is None
    before = slack.canvas_calls()
    tried = len(attempts)
    assert tried > 0

    failing[0] = False
    now[0] += canvas._LINK_RETRY_SECS - 1
    world.refresh()
    assert len(attempts) == tried  # too soon, even though the store recovered
    assert _record() is None

    now[0] += 2
    world.refresh()
    record = _record()
    assert record is not None and record.work_canvas_id == "F0CANVAS001"
    assert record.work_canvas_link == f"https://slack.example/docs/{TEAM}/F0CANVAS001"
    assert record.work_canvas_sessions == (world.binding.session_key,)
    assert len(attempts) == tried + 1

    now[0] += canvas._LINK_RETRY_SECS + 1
    world.refresh()
    assert len(attempts) == tried + 1  # a successful save clears the pending retry
    assert slack.canvas_calls() == before


def test_a_stopped_thread_writes_nothing_to_the_canvas(world, slack, _floor_monkeypatch):
    world.worker("it_00000001")
    world.refresh()
    _floor_monkeypatch.setattr(surface, "commit_if_not_stopped", lambda room: room != ROOM)
    world.live["chat-it_00000001"] = "idle"
    world.refresh()
    assert slack.of("replace_canvas") == []


def test_rows_a_threads_own_gate_refused_never_ride_another_threads_write(
    world, slack, _floor_monkeypatch
):
    world.worker("it_00000001", title="Fix the login")
    world.refresh()
    _slot, other = world.thread(OTHER_ANCHOR)
    # The first thread is stopped: its changed row is refused at its own send gate.
    _floor_monkeypatch.setattr(surface, "commit_if_not_stopped", lambda room: room != ROOM)
    world.items[0].title = "Refused title"
    world.refresh()
    assert slack.of("replace_canvas") == []

    world.refresh(other)  # the other thread writes the channel's document
    document = slack.ours
    assert document.count("**Conductor thread, started") == 2
    assert document.count("| `Refused title` |") == 1  # the other thread's own row
    assert document.count("| `Fix the login` |") == 1  # the stopped thread's last shown row


def test_an_ended_threads_removal_held_back_by_slack_is_tried_again_by_its_own_timer(
    world, slack, _floor_monkeypatch
):
    now = [5000.0]
    _floor_monkeypatch.setattr(publisher, "_clock", lambda: now[0])
    world.worker("it_00000001")
    world.refresh()
    world.store.end_thread_binding(CHANNEL, ANCHOR)

    async def _end() -> None:
        written = asyncio.Event()
        real_replace = slack.replace_canvas

        async def _replace(channel, canvas_id, markdown):
            await real_replace(channel, canvas_id, markdown)
            written.set()

        _floor_monkeypatch.setattr(slack, "replace_canvas", _replace)
        canvas._not_before[CHANNEL] = now[0] + 0.01  # Slack asked to wait
        await canvas.drop(world.binding)
        assert slack.of("replace_canvas") == []
        now[0] += 1
        # The timer fires, and the removal it starts writes the document.
        await asyncio.wait_for(written.wait(), _LOST_RUN_SECS)

    asyncio.run(_end())
    assert slack.ours == f"{canvas.NOTICE}\n\n{canvas.EMPTY}\n"
    assert canvas.take_retry(ROOM) == 0.0  # no board refresh is asked to carry it


def test_a_shutdown_right_after_the_create_does_not_lose_the_canvas(
    world, slack, _floor_monkeypatch
):
    async def _cancelled(channel, canvas_id):
        raise asyncio.CancelledError

    _floor_monkeypatch.setattr(slack, "set_canvas_read_only", _cancelled)
    world.worker("it_00000001")
    snapshot = asyncio.run(board_pkg.read(world.binding))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(canvas._sync(world.binding, snapshot, lambda key: "", None))
    assert _record().work_canvas_id == "F0CANVAS001"

    canvas.reset_for_tests()  # the gateway restarted
    world.live["chat-it_00000001"] = "idle"
    world.refresh()
    assert len(slack.of("create_canvas")) == 1
    assert [c[2] for c in slack.of("replace_canvas")] == ["F0CANVAS001"]


def test_a_permalink_that_could_not_be_read_is_asked_for_again_without_a_change(
    world, slack, _floor_monkeypatch
):
    now = [5000.0]
    _floor_monkeypatch.setattr(publisher, "_clock", lambda: now[0])
    slack.fail["canvas_permalink"] = "internal_error"
    world.worker("it_00000001")
    world.refresh()
    assert render.CANVAS_LINK_TEXT not in str(slack.of("post_blocks"))

    now[0] += 30
    world.refresh()  # too soon: not asked again
    assert len(slack.of("canvas_permalink")) == 1
    now[0] += 31
    world.refresh()
    assert len(slack.of("canvas_permalink")) == 2
    assert len(slack.of("create_canvas")) == 1 and slack.of("replace_canvas") == []
    assert _record().work_canvas_link == f"https://slack.example/docs/{TEAM}/F0CANVAS001"
    # The same pass edits the thread's board to link it.
    assert render.CANVAS_LINK_TEXT in str(slack.of("update_message")[-1])


def test_a_channel_policy_refusal_is_waited_out_not_latched(world, slack, _floor_monkeypatch):
    now = [5000.0]
    _floor_monkeypatch.setattr(publisher, "_clock", lambda: now[0])
    real_create, refuse = slack.create_canvas, [True]

    async def _create(channel, title, markdown):
        if refuse[0]:
            raise SlackChannelRefused(f"{channel} is not allowed")
        return await real_create(channel, title, markdown)

    _floor_monkeypatch.setattr(slack, "create_canvas", _create)
    world.worker("it_00000001")
    world.refresh()
    assert CHANNEL not in canvas._off and slack.of("create_canvas") == []

    refuse[0] = False  # the policy admits the channel again
    now[0] += canvas.RETRY_SECS + 1
    world.refresh()
    assert len(slack.of("create_canvas")) == 1


def test_taking_a_thread_out_never_makes_a_canvas(world, slack):
    world.worker("it_00000001")
    world.refresh()
    _slot, other = world.thread(OTHER_ANCHOR)
    world.refresh(other)
    del slack.docs["F0CANVAS001"]  # a person deleted it
    world.store.end_thread_binding(CHANNEL, ANCHOR)
    asyncio.run(canvas.drop(world.binding))
    assert len(slack.of("create_canvas")) == 1

    world.live["chat-it_00000001"] = "idle"
    world.refresh(other)  # a live thread makes it again, with what was shown
    assert len(slack.of("create_canvas")) == 2
    assert slack.ours.count("**Conductor thread, started") == 1


# ── a code channel is as it was ────────────────────────────────────────────


def test_only_a_conductor_thread_keeps_a_canvas_a_code_channel_does_not(
    world, slack, _floor_monkeypatch
):
    synced: list[str] = []

    async def _sync(binding, snapshot, **_kw):
        synced.append(binding.channel_id)

    async def _nothing(*_a, **_kw):
        return ""

    from kiro_crew.slack.code_channels import tabs

    _floor_monkeypatch.setattr(canvas, "sync", _sync)
    _floor_monkeypatch.setattr(publisher, "publish", _nothing)
    _floor_monkeypatch.setattr(tabs, "publish_workers", _nothing)
    source.set_scope_predicate(lambda state, binding: True)
    _floor_monkeypatch.setattr(source, "_activation_admits", lambda binding: True)
    snapshot = model.BoardSnapshot(rows=(model.WorkerRow("it_1", "Fix it", model.WORKING),))
    code_channel = Binding(
        channel_id="C0CODE00001", team_id=TEAM, session_key="chat-code", anchor_ts="1.1"
    )

    asyncio.run(board_pkg.publish(code_channel, snapshot))
    assert synced == []
    asyncio.run(board_pkg.publish(world.binding, snapshot))
    assert synced == [CHANNEL]


# ── the Slack calls, and the scope in the manifest ─────────────────────────


@pytest.mark.asyncio
async def test_over_the_wire_the_client_makes_its_own_canvas_and_replaces_only_that_id(
    monkeypatch,
):
    content = {"type": "markdown", "markdown": "doc"}
    async with slack_wire(monkeypatch) as wire:
        wire.respond("canvases.create", {"canvas_id": "F0NEW000001"})
        wire.respond("files.info", {"file": {"permalink": "https://x.slack.example/docs/T1/F1"}})
        real = wire.client

        assert await real.create_canvas("C0CHANNEL01", "Title", "doc") == "F0NEW000001"
        await real.replace_canvas("C0CHANNEL01", "F0NEW000001", "doc")
        await real.set_canvas_read_only("C0CHANNEL01", "F0NEW000001")
        assert await real.canvas_permalink("F0NEW000001") == "https://x.slack.example/docs/T1/F1"

    (create,) = wire.sent("canvases.create")
    assert create.args == {
        "title": "Title",
        "channel_id": "C0CHANNEL01",
        "document_content": content,
    }
    # One whole-document replace of the id it was given: no section id, no other operation.
    (edit,) = wire.sent("canvases.edit")
    assert edit.args == {
        "canvas_id": "F0NEW000001",
        "changes": [{"operation": "replace", "document_content": content}],
    }
    (access,) = wire.sent("canvases.access.set")
    assert access.args == {
        "canvas_id": "F0NEW000001",
        "access_level": "read",
        "channel_ids": "C0CHANNEL01",  # the SDK joins the list, as Slack takes it
    }
    assert [c.method for c in wire.calls] == [
        "canvases.create",
        "canvases.edit",
        "canvases.access.set",
        "files.info",
    ]


@pytest.mark.parametrize(
    "call, args",
    [
        ("create_canvas", ("Title", "doc")),
        ("replace_canvas", ("F0NEW000001", "doc")),
        ("set_canvas_read_only", ("F0NEW000001",)),
    ],
)
def test_a_channel_the_policy_refuses_gets_no_canvas_call(_floor_monkeypatch, call, args):
    def _refuse(channel):
        raise SlackChannelRefused(f"{channel} is not allowed")

    _floor_monkeypatch.setattr(slack_client, "require_channel", _refuse)
    web = AsyncMock()
    real = slack_client.RealSlackClient.__new__(slack_client.RealSlackClient)
    real._web = web
    with pytest.raises(SlackChannelRefused):
        asyncio.run(getattr(real, call)("C0CHANNEL01", *args))
    assert web.mock_calls == []


def test_the_manifest_offers_the_scope_without_code_channels_and_asks_for_it_with_them():
    base = slack_manifest.render("kirocrew")
    assert "      # - canvases:write\n" in base
    assert canvas.SCOPE not in slack_manifest.requirements(frozenset()).bot_scopes
    with_code = slack_manifest.render("kirocrew", features={slack_manifest.CODE_CHANNELS})
    assert "      - canvases:write\n" in with_code and "# - canvases:write" not in with_code
