"""The rows the cancelled-turn restore reads name the turn the Stop cut off.

After a Stop, the backend drops the stopped turn from its own log, so on a warm
session ``build_cancelled_turn_preamble`` is what tells the model what was
stopped. ``context._newest_turn_rows`` picks the transcript rows it reads:

- A turn that runs tools writes several rows per call (the assistant segment
  before each call and the call's ``tool`` rows), so the read goes back past the
  newest 20 rows until it holds the stopped turn's request.
- A turn a wake opened (a worker's report, ``subagent``, or a monitor cycle,
  ``nudge``) holds no request of the person's, so the read starts at the wake and
  the answered request before it is never restored as the stopped one.
"""

from __future__ import annotations

import itertools
import json
from pathlib import Path

import pytest

from kiro_crew import context
from kiro_crew.context import build_cancelled_turn_preamble
from kiro_crew.context_assembly.cancelled_turn_rows import CANCELLED_TURN_MAX_ROWS
from kiro_crew.dashboard.system_notices import (
    SESSION_RELOAD_KIND,
    SESSION_RELOAD_READY_TEXT,
    SYSTEM_NOTICE_KINDS,
)
from kiro_crew.history import ConversationLog

KEY = "dashboard:stopped-turn"
REQUEST = "migrate the billing tables to the new schema"
EARLIER = "summarise the open pull requests"
EARLIER_ANSWER = "Here are the open pull requests: ..."
STOP = json.dumps({"kind": "stop_event", "id": "stop-1", "state": "stopped", "outcome": "soft"})


def _tool_turn(log: ConversationLog, calls: int) -> None:
    for i in range(calls):
        log.append(KEY, "assistant", f"step {i}")
        log.append(KEY, "tool", json.dumps({"tool_call_id": f"c{i}", "status": "pending"}))
        log.append(KEY, "tool", json.dumps({"tool_call_id": f"c{i}", "status": "completed"}))


def _stopped_turn(tmp_path: Path, calls: int, *, marker: bool = True) -> ConversationLog:
    log = ConversationLog(base_dir=tmp_path)
    log.append(KEY, "user", "an earlier request")
    log.append(KEY, "assistant", "an earlier answer")
    log.append(KEY, "user", REQUEST)
    _tool_turn(log, calls)
    if marker:
        log.append(KEY, "system", STOP)
    return log


def _stopped_wake(tmp_path: Path, opener: str, *, marker: bool = True) -> ConversationLog:
    log = ConversationLog(base_dir=tmp_path)
    log.append(KEY, "user", EARLIER)
    log.append(KEY, "assistant", EARLIER_ANSWER)
    log.append(KEY, opener, "worker report: the build finished")
    log.append(KEY, "assistant", "Reading the worker report")
    if marker:
        log.append(KEY, "system", STOP)
    return log


def _rows(log: ConversationLog) -> list[dict]:
    return log.read_newest_first(KEY, context._newest_turn_rows)


@pytest.mark.parametrize("calls", [3, 6, 7, 10, 30])
def test_a_stopped_turn_is_restored_whatever_its_tool_calls(tmp_path: Path, calls: int) -> None:
    log = _stopped_turn(tmp_path, calls)

    result = build_cancelled_turn_preamble(log, KEY)

    assert f"Cancelled user request:\n{REQUEST}\n" in result
    assert f"step {calls - 1}" in result
    assert "an earlier request" not in result


@pytest.mark.parametrize("calls", [3, 10])
def test_a_channel_stop_of_a_long_turn_is_restored(tmp_path: Path, calls: int) -> None:
    # A channel Stop writes no marker: the newest request is the stopped one.
    log = _stopped_turn(tmp_path, calls, marker=False)

    assert f"Cancelled user request:\n{REQUEST}\n" in build_cancelled_turn_preamble(log, KEY)


@pytest.mark.parametrize("queued", [False, True])
def test_a_window_that_holds_the_request_is_read_as_the_newest_20_rows(
    tmp_path: Path, queued: bool
) -> None:
    log = ConversationLog(base_dir=tmp_path)
    for i in range(30):
        log.append(KEY, "user", f"old request {i}")
        log.append(KEY, "assistant", f"old answer {i}")
    log.append(KEY, "user", REQUEST)
    _tool_turn(log, 3)
    log.append(KEY, "system", STOP)
    if queued:
        # The dashboard's drained queue row can already sit after its own marker.
        log.append(KEY, "user", "queued follow-up")

    newest_20 = log.read_newest_first(KEY, lambda rows: list(itertools.islice(rows, 20)))

    assert _rows(log) == newest_20[::-1]


def test_the_read_stops_at_the_stopped_request(tmp_path: Path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    for i in range(200):
        log.append(KEY, "user", f"old request {i}")
        log.append(KEY, "assistant", f"old answer {i}")
    log.append(KEY, "user", REQUEST)
    for i in range(10):
        log.append(KEY, "assistant", f"step {i}")
        log.append(KEY, "tool", json.dumps({"tool_call_id": f"c{i}"}))
    log.append(KEY, "system", STOP)

    rows = _rows(log)

    assert rows[0]["content"] == REQUEST
    assert len(rows) == 1 + 2 * 10 + 1


def test_the_read_is_bounded(tmp_path: Path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    log.append(KEY, "user", REQUEST)
    for i in range(CANCELLED_TURN_MAX_ROWS + 50):
        log.append(KEY, "tool", f"step {i}")
    log.append(KEY, "system", STOP)

    assert len(_rows(log)) == CANCELLED_TURN_MAX_ROWS
    assert build_cancelled_turn_preamble(log, KEY) == ""


@pytest.mark.parametrize("opener", ["subagent", "nudge"])
def test_a_stopped_wake_turn_names_no_answered_request(tmp_path: Path, opener: str) -> None:
    log = _stopped_wake(tmp_path, opener)

    assert build_cancelled_turn_preamble(log, KEY) == ""
    assert build_cancelled_turn_preamble(log, KEY, newest_request=True) == ""


@pytest.mark.parametrize("opener", ["subagent", "nudge"])
def test_a_channel_stop_of_a_wake_turn_names_no_answered_request(
    tmp_path: Path, opener: str
) -> None:
    # A channel Stop writes no marker; Telegram reads with ``newest_request``.
    log = _stopped_wake(tmp_path, opener, marker=False)

    assert build_cancelled_turn_preamble(log, KEY) == ""
    assert build_cancelled_turn_preamble(log, KEY, newest_request=True) == ""


def test_only_the_newest_marker_bounds_a_stopped_wake(tmp_path: Path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    log.append(KEY, "user", "an earlier stopped request")
    log.append(KEY, "system", STOP)
    log.append(KEY, "user", EARLIER)
    log.append(KEY, "assistant", EARLIER_ANSWER)
    log.append(KEY, "subagent", "worker report: the build finished")
    log.append(KEY, "assistant", "Reading the worker report")
    log.append(KEY, "system", STOP)

    assert build_cancelled_turn_preamble(log, KEY) == ""


def test_a_queued_row_after_a_stopped_wake_does_not_bring_back_the_answered_request(
    tmp_path: Path,
) -> None:
    # The dashboard's drained queue row can already sit after its own marker.
    log = _stopped_wake(tmp_path, "subagent")
    log.append(KEY, "user", "queued follow-up")

    assert build_cancelled_turn_preamble(log, KEY) == ""


def test_a_newer_stopped_request_after_a_stopped_wake_is_still_named(tmp_path: Path) -> None:
    # The marker is an older surface's Stop; the request after it is the stopped one.
    log = _stopped_wake(tmp_path, "subagent")
    log.append(KEY, "user", "deploy now")
    log.append(KEY, "assistant", "Deploying")

    result = build_cancelled_turn_preamble(log, KEY, newest_request=True)

    assert "Cancelled user request:\ndeploy now\n" in result
    assert EARLIER not in result


def test_a_stopped_user_turn_after_a_wake_is_still_restored(tmp_path: Path) -> None:
    log = _stopped_wake(tmp_path, "subagent", marker=False)
    log.append(KEY, "assistant", "The build is green.")
    log.append(KEY, "user", "now deploy it")
    log.append(KEY, "assistant", "Deploying")
    log.append(KEY, "system", STOP)

    result = build_cancelled_turn_preamble(log, KEY)

    assert "Cancelled user request:\nnow deploy it\n" in result
    assert "Partial assistant response before cancel:\nDeploying\n" in result


def test_a_long_stopped_wake_turn_is_read_from_the_wake(tmp_path: Path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    log.append(KEY, "user", EARLIER)
    log.append(KEY, "assistant", EARLIER_ANSWER)
    log.append(KEY, "subagent", "worker report: the build finished")
    _tool_turn(log, 10)
    log.append(KEY, "system", STOP)

    rows = _rows(log)

    assert rows[0]["role"] == "subagent"
    assert build_cancelled_turn_preamble(log, KEY) == ""


def _older_dashboard_stop(log: ConversationLog, calls: int) -> None:
    log.append(KEY, "user", "an older stopped request")
    _tool_turn(log, calls)
    log.append(KEY, "system", STOP)


@pytest.mark.parametrize("older_calls", [0, 10])
def test_a_channel_stop_of_a_wake_turn_that_ran_is_not_bounded_by_an_older_marker(
    tmp_path: Path, older_calls: int
) -> None:
    # A channel Stop writes no marker, so the newest marker is an older dashboard
    # Stop's. The wake ran after it, so the wake opens the stopped turn, whether
    # the older request sits inside the newest 20 rows (0 tool calls) or past them.
    log = ConversationLog(base_dir=tmp_path)
    _older_dashboard_stop(log, older_calls)
    log.append(KEY, "subagent", "worker report: the build finished")
    log.append(KEY, "assistant", "Reading the worker report")

    assert _rows(log)[0]["role"] == "subagent"
    assert build_cancelled_turn_preamble(log, KEY) == ""
    assert build_cancelled_turn_preamble(log, KEY, newest_request=True) == ""


@pytest.mark.parametrize("older_calls", [0, 10])
def test_a_channel_stop_of_a_user_turn_that_ran_is_not_bounded_by_an_older_marker(
    tmp_path: Path, older_calls: int
) -> None:
    log = ConversationLog(base_dir=tmp_path)
    _older_dashboard_stop(log, older_calls)
    log.append(KEY, "user", REQUEST)
    _tool_turn(log, 1)

    for newest_request in (False, True):
        result = build_cancelled_turn_preamble(log, KEY, newest_request=newest_request)

        assert f"Cancelled user request:\n{REQUEST}\n" in result
        assert "an older stopped request" not in result


def test_a_report_saved_after_the_stop_keeps_the_stopped_request(tmp_path: Path) -> None:
    # After a person's Stop a sub-agent's report is saved and waits for the next
    # turn: no run follows it, so the marker still bounds the stopped user turn.
    log = ConversationLog(base_dir=tmp_path)
    log.append(KEY, "user", EARLIER)
    log.append(KEY, "assistant", EARLIER_ANSWER)
    log.append(KEY, "user", REQUEST)
    _tool_turn(log, 2)
    log.append(KEY, "system", STOP)
    log.append(KEY, "subagent", "worker report: the build finished")

    result = build_cancelled_turn_preamble(log, KEY)

    assert f"Cancelled user request:\n{REQUEST}\n" in result
    assert "step 1" in result


def _answered_tool_turn(log: ConversationLog, calls: int) -> None:
    log.append(KEY, "user", EARLIER)
    _tool_turn(log, calls)
    log.append(KEY, "assistant", EARLIER_ANSWER)


@pytest.mark.parametrize("marker", [True, False])
@pytest.mark.parametrize("cron_calls", [0, 8])
def test_a_stopped_cron_turn_after_a_long_answered_turn_names_no_request(
    tmp_path: Path, marker: bool, cron_calls: int
) -> None:
    # A cron delivery opens its turn with an ``inject`` row, which is not read as
    # the opener; the read keeps to the newest 20 rows past it, so the answered
    # request further back is not restored as the stopped one.
    log = ConversationLog(base_dir=tmp_path)
    _answered_tool_turn(log, 10)
    log.append(KEY, "inject", "nightly report", extra_meta={"injectKind": "cron"})
    log.append(KEY, "assistant", "Running the nightly report")
    _tool_turn(log, cron_calls)
    if marker:
        log.append(KEY, "system", STOP)

    assert build_cancelled_turn_preamble(log, KEY) == ""
    assert build_cancelled_turn_preamble(log, KEY, newest_request=True) == ""


def test_a_stopped_cron_turn_reads_the_newest_20_rows(tmp_path: Path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    for i in range(30):
        log.append(KEY, "user", f"old request {i}")
        log.append(KEY, "assistant", f"old answer {i}")
    _answered_tool_turn(log, 3)
    log.append(KEY, "inject", "nightly report", extra_meta={"injectKind": "cron"})
    log.append(KEY, "assistant", "Running the nightly report")
    log.append(KEY, "system", STOP)

    newest_20 = log.read_newest_first(KEY, lambda rows: list(itertools.islice(rows, 20)))

    assert _rows(log) == newest_20[::-1]


@pytest.mark.parametrize("kind", ["recovery", "user_replay"])
def test_a_continuing_inject_inside_a_long_stopped_turn_keeps_its_request(
    tmp_path: Path, kind: str
) -> None:
    log = ConversationLog(base_dir=tmp_path)
    log.append(KEY, "user", REQUEST)
    _tool_turn(log, 5)
    log.append(KEY, "inject", "continue the request", extra_meta={"injectKind": kind})
    _tool_turn(log, 5)
    log.append(KEY, "system", STOP)

    assert f"Cancelled user request:\n{REQUEST}\n" in build_cancelled_turn_preamble(log, KEY)


def test_a_cron_turn_that_ran_after_an_older_marker_names_no_older_request(
    tmp_path: Path,
) -> None:
    # A channel Stop of a cron-opened turn that ran: the newest marker is an older
    # Stop's, and the request before it lies past the newest 20 rows.
    log = ConversationLog(base_dir=tmp_path)
    _older_dashboard_stop(log, 10)
    log.append(KEY, "inject", "nightly report", extra_meta={"injectKind": "cron"})
    log.append(KEY, "assistant", "Running the nightly report")
    _tool_turn(log, 3)

    assert build_cancelled_turn_preamble(log, KEY) == ""
    assert build_cancelled_turn_preamble(log, KEY, newest_request=True) == ""


def _local_command(log: ConversationLog, command: str) -> None:
    log.append(KEY, "user", command)
    log.append(KEY, "assistant", f"{command} answered here", extra_meta={"localCommand": True})


@pytest.mark.parametrize("command", ["/prompts", "/goal"])
@pytest.mark.parametrize("then_continue", [False, True])
def test_a_locally_answered_command_after_the_stop_keeps_the_stopped_request(
    tmp_path: Path, command: str, then_continue: bool
) -> None:
    # The dashboard answers the command itself, so the model never saw it: the
    # marker still bounds the stopped turn, whose request is restored.
    log = ConversationLog(base_dir=tmp_path)
    log.append(KEY, "user", EARLIER)
    log.append(KEY, "assistant", EARLIER_ANSWER)
    log.append(KEY, "user", REQUEST)
    _tool_turn(log, 2)
    log.append(KEY, "system", STOP)
    _local_command(log, command)
    if then_continue:
        log.append(KEY, "user", "continue")

    result = build_cancelled_turn_preamble(log, KEY)

    assert f"Cancelled user request:\n{REQUEST}\n" in result
    assert f"Cancelled user request:\n{command}" not in result
    if not then_continue:
        result = build_cancelled_turn_preamble(log, KEY, newest_request=True)
        assert f"Cancelled user request:\n{REQUEST}\n" in result


@pytest.mark.parametrize("older_marker", [False, True])
def test_a_local_command_after_a_channel_stop_keeps_the_stopped_request(
    tmp_path: Path, older_marker: bool
) -> None:
    # A channel Stop writes no marker: the stopped turn is the newest one that
    # ran, and the command answered after it is left out of the rows.
    log = ConversationLog(base_dir=tmp_path)
    if older_marker:
        _older_dashboard_stop(log, 0)
    log.append(KEY, "user", REQUEST)
    _tool_turn(log, 1)
    _local_command(log, "/prompts")

    for newest_request in (False, True):
        result = build_cancelled_turn_preamble(log, KEY, newest_request=newest_request)

        assert f"Cancelled user request:\n{REQUEST}\n" in result
        assert "/prompts" not in result
    assert all(row["content"] != "/prompts" for row in _rows(log))


def test_a_model_turn_after_a_local_command_still_opens_the_stopped_turn(
    tmp_path: Path,
) -> None:
    log = ConversationLog(base_dir=tmp_path)
    _older_dashboard_stop(log, 0)
    _local_command(log, "/prompts")
    log.append(KEY, "user", REQUEST)
    _tool_turn(log, 1)

    result = build_cancelled_turn_preamble(log, KEY)

    assert f"Cancelled user request:\n{REQUEST}\n" in result
    assert "an older stopped request" not in result


def _stopped_dashboard_turn(tmp_path: Path) -> ConversationLog:
    log = ConversationLog(base_dir=tmp_path)
    log.append(KEY, "user", EARLIER)
    log.append(KEY, "assistant", EARLIER_ANSWER)
    log.append(KEY, "user", REQUEST)
    _tool_turn(log, 2)
    log.append(KEY, "system", STOP)
    return log


@pytest.mark.parametrize(
    "notice", ["Conversation compacted: the billing work so far", "Error: Compaction failed."]
)
def test_a_compact_after_the_stop_keeps_the_stopped_request(tmp_path: Path, notice: str) -> None:
    # A supported /compact answers with a compaction notice, not a model turn,
    # so the marker still bounds the stopped turn.
    log = _stopped_dashboard_turn(tmp_path)
    log.append(KEY, "user", "/compact")
    log.append(KEY, "assistant", notice, extra_meta={"kind": "compaction"})

    result = build_cancelled_turn_preamble(log, KEY)

    assert f"Cancelled user request:\n{REQUEST}\n" in result
    assert "Cancelled user request:\n/compact" not in result
    assert notice not in result


def test_a_reload_after_the_stop_keeps_the_stopped_request(tmp_path: Path) -> None:
    # The reload's notices are no model turn, so a local command answered before
    # the reload is still left out and the marker bounds the stopped turn.
    log = _stopped_dashboard_turn(tmp_path)
    _local_command(log, "/prompts")
    for text in ("Session reloaded.", SESSION_RELOAD_READY_TEXT):
        log.append(KEY, "assistant", text, extra_meta={"kind": SESSION_RELOAD_KIND})

    result = build_cancelled_turn_preamble(log, KEY)

    assert f"Cancelled user request:\n{REQUEST}\n" in result
    assert "Cancelled user request:\n/prompts" not in result
    assert SESSION_RELOAD_READY_TEXT not in result


def test_a_compaction_notice_inside_the_stopped_turn_keeps_its_request(tmp_path: Path) -> None:
    # Auto-compaction can report before the turn's first reply; the request it
    # follows is the person's, not a locally answered command.
    log = ConversationLog(base_dir=tmp_path)
    log.append(KEY, "user", EARLIER)
    log.append(KEY, "assistant", EARLIER_ANSWER)
    log.append(KEY, "user", REQUEST)
    log.append(KEY, "assistant", "Conversation compacted.", extra_meta={"kind": "compaction"})
    log.append(KEY, "system", STOP)

    for newest_request in (False, True):
        result = build_cancelled_turn_preamble(log, KEY, newest_request=newest_request)

        assert f"Cancelled user request:\n{REQUEST}\n" in result


@pytest.mark.parametrize("kind", sorted(SYSTEM_NOTICE_KINDS))
def test_a_notice_after_a_local_command_keeps_the_stopped_request(
    tmp_path: Path, kind: str
) -> None:
    # A Task Runner notice, a switch or a memory change can land at any moment;
    # it is no model turn, so the command before it is still left out.
    log = _stopped_dashboard_turn(tmp_path)
    _local_command(log, "/prompts")
    log.append(KEY, "assistant", "a notice about the session", extra_meta={"kind": kind})

    result = build_cancelled_turn_preamble(log, KEY)

    assert f"Cancelled user request:\n{REQUEST}\n" in result
    assert "Cancelled user request:\n/prompts" not in result


@pytest.mark.parametrize("kind", sorted(SYSTEM_NOTICE_KINDS))
def test_a_notice_after_a_queued_request_keeps_the_stopped_request(
    tmp_path: Path, kind: str
) -> None:
    # A request saved after the Stop that has not run yet leaves the marker as
    # this Stop's, and a notice after it is no run of its own.
    log = _stopped_dashboard_turn(tmp_path)
    log.append(KEY, "user", "the queued request")
    log.append(KEY, "assistant", "a notice about the session", extra_meta={"kind": kind})

    result = build_cancelled_turn_preamble(log, KEY)

    assert f"Cancelled user request:\n{REQUEST}\n" in result
    assert "Cancelled user request:\nthe queued request" not in result
