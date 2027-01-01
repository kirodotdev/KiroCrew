"""An auto-compaction line written under an error row leaves the turn failed.

A turn that ends in an error is compacted when it passed the threshold, so the
"Auto-compacted" line lands after the error row. Every reader that asks how the newest
turn ended has to look through that line, as ``system_notices`` says.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import cli_chat_headless, system_notice_kinds
from kiro_crew.dashboard import (
    desktop_routine,
    gateway_notice,
    live_voice_tasks,
    openai_compat,
    restart_resume,
    slot_projection,
)
from kiro_crew.dashboard.chat_api import continue_turn
from kiro_crew.dashboard.slot_persistence import turn_marker

USER = {"role": "user", "content": "go"}
ERROR = {"role": "error", "content": "the turn failed"}
NOTICE = {"role": "assistant", "content": "Auto-compacted at 70%.", "meta": {"kind": "compaction"}}
PICKER_SWITCH = {
    "role": "assistant",
    "content": "Switched to agent: reviewer",
    "meta": {"kind": "session_switch"},
}
REPLY = {"role": "assistant", "content": "done"}

_PROBE = (
    Path(cli_chat_headless.__file__).parent
    / "builtin_skills/pipeline-conductor/scripts/fleet_probe_sessions.py"
)


@pytest.fixture(scope="module")
def probe():
    spec = importlib.util.spec_from_file_location("fleet_probe_sessions_notice_test", _PROBE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_headless_run_reports_the_error():
    assert cli_chat_headless.last_agent_turn([USER, ERROR, NOTICE]) == ("error", "the turn failed")


def test_a_headless_run_prints_the_answer_and_not_the_notice():
    assert cli_chat_headless.last_agent_turn([USER, REPLY, NOTICE]) == ("assistant", "done")


@pytest.mark.parametrize(("last", "reason"), [(NOTICE, "the turn failed"), (REPLY, None)])
def test_an_api_completion_stays_failed_until_a_reply_follows(last, reason):
    outcome = openai_compat._TurnOutcome()
    for row in (USER, ERROR, last):
        outcome.observe(row)
    assert outcome.reason == reason


@pytest.mark.parametrize(
    ("last", "offered"), [(NOTICE, True), (PICKER_SWITCH, True), (REPLY, False)]
)
def test_an_unsent_message_is_still_offered_again(last, offered):
    record = (ERROR, "go", {})
    assert (continue_turn.unsent_resend([USER, ERROR, last], record) is not None) is offered


@pytest.mark.parametrize(("last", "cut"), [(NOTICE, True), (REPLY, False)])
def test_a_turn_cut_by_a_removed_install_is_still_resumed(monkeypatch, last, cut):
    card = {
        "role": "error",
        "content": "removed",
        "meta": {
            gateway_notice.GATEWAY_NOTICE_META_KEY: gateway_notice.GATEWAY_NOTICE_INSTALL_REMOVED
        },
    }
    monkeypatch.setattr(slot_projection, "summary_rows", lambda _slot: [USER, card, last])
    assert restart_resume.cut_by_removed_install(SimpleNamespace()) is cut


@pytest.mark.parametrize(("last", "shows"), [(NOTICE, True), (REPLY, False)])
def test_a_restart_finds_how_the_newest_turn_ended(last, shows):
    stop = {"role": "system", "content": "", "cls": json.dumps({"kind": "stop_event", "id": "s"})}
    refused = {"role": "error", "content": "no", "meta": {"kind": "model_unavailable"}}
    assert turn_marker._latest_turn_shows_an_error([USER, ERROR, last]) is shows
    assert turn_marker._latest_turn_was_deliberately_stopped([USER, stop, last]) is shows
    assert turn_marker._latest_turn_settled_by_refused_model([USER, refused, last]) is shows


def test_the_fleet_probe_reports_the_error(probe):
    assert probe._classify([USER, ERROR, NOTICE], []) == ("ERR", "the turn failed")


def test_the_fleet_probe_knows_every_notice_kind(probe):
    assert probe._SYSTEM_NOTICE_KINDS == system_notice_kinds.SYSTEM_NOTICE_KINDS


@pytest.mark.parametrize(
    ("rows", "how"),
    [
        ([ERROR, NOTICE], (desktop_routine.FAILED, "the turn failed")),
        ([REPLY, NOTICE], (desktop_routine.DONE, "done")),
        ([NOTICE], None),
    ],
)
def test_a_routine_files_how_its_run_went_and_not_the_notice(rows, how):
    run = SimpleNamespace(run_id="r1")
    now = SimpleNamespace(run_id="r1", state="idle", reason="")
    hold = SimpleNamespace(snapshot=lambda: now, was_lost=lambda _run: False)
    agent = SimpleNamespace(hold=hold, stopped_run="", last_rows={})
    slot = SimpleNamespace(messages=[USER, *rows])
    assert desktop_routine._outcome(agent, slot, run, slot.messages[0]) == how


@pytest.mark.parametrize(
    ("rows", "words"),
    [
        ([ERROR, NOTICE], ("error", "the turn failed")),
        ([REPLY, NOTICE], ("assistant", "done")),
        ([NOTICE], ("", "")),
    ],
)
def test_the_live_voice_tells_the_last_words_and_not_the_notice(rows, words):
    slot = SimpleNamespace(sidebar_messages=lambda: [USER, *rows])
    assert live_voice_tasks._last_words(slot) == words
