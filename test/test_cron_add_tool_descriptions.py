"""The ``cron_add`` tool describes what its ``command`` and ``timeout`` really do.

A command job runs ``job.command`` as written: the gateway never hands the job's
``message`` to it (``slack/gateway_runtime/cron_exec.py`` calls
``run_command_sandboxed`` with the command text and no message). And the tool's
own schema bounds ``timeout``, so the description states that range, read from
``CRON_ADD_SCHEMA`` here so the two cannot drift.

A job a dashboard chat schedules runs on its own session, so its ``channel`` and
``persistent_session`` descriptions, and the ``cron_add`` reply, say where its
results go instead of promising that chat.
"""

from __future__ import annotations

import inspect
from unittest.mock import patch

import pytest

from kiro_crew.cron_script import run_command_sandboxed
from kiro_crew.mcp_cron import _call_tool_inner
from kiro_crew.mcp_cron_tool_list import _list_tools
from kiro_crew.mcp_instructions import CRON
from kiro_crew.validation_parts.cron_schemas import CRON_ADD_SCHEMA


def _cron_add_properties() -> dict:
    tool = next(t for t in _list_tools() if t["name"] == "cron_add")
    return tool["inputSchema"]["properties"]


def test_the_command_runner_takes_no_message():
    assert "message" not in inspect.signature(run_command_sandboxed).parameters


def test_the_command_description_does_not_promise_the_message_as_arguments():
    text = _cron_add_properties()["command"]["description"]
    assert "passed as arguments" not in text
    assert "nor passed to the command" in text


def test_the_timeout_description_states_the_schema_range():
    spec = next(s for s in CRON_ADD_SCHEMA.fields if s.name == "timeout")
    text = _cron_add_properties()["timeout"]["description"]
    assert f"{int(spec.min_val)}..{int(spec.max_val)}" in text


def test_the_description_says_a_bots_scheduled_turn_cannot_message_sessions():
    """A Bot's scheduled agent turn runs on its worker, which has no session tools."""
    tool = next(t for t in _list_tools() if t["name"] == "cron_add")
    text = tool["description"]
    assert "runs on its worker" in text
    assert "cannot message other sessions" in text
    assert "worker report" in text


def test_the_script_description_says_session_calls_reach_only_sessions_the_cron_created():
    """The gateway refuses a script cron's session calls on a slot another creator made."""
    text = _cron_add_properties()["script"]["description"]
    assert "reach only sessions this cron created" in text
    assert "another creator made" in text
    assert "not_creator" in text


def test_send_to_session_docstring_names_the_not_creator_refusal():
    from kiro_crew.cron_script_context import ScriptContext

    doc = ScriptContext.send_to_session.__doc__ or ""
    assert "another creator made" in doc
    assert "not_creator" in doc


def test_the_session_call_texts_name_the_bot_refusal_and_what_to_use_instead():
    """A cron bound to a Bot is refused the session calls; each text says so and names notify."""
    from kiro_crew.cron_script_context import ScriptContext

    texts = [_cron_add_properties()["script"]["description"]] + [
        getattr(ScriptContext, name).__doc__ or ""
        for name in ("open_session", "send_to_session", "set_session_mode")
    ]
    for text in texts:
        assert "member_scope_denied" in text
        assert 'notify(text, session="origin")' in text


@pytest.mark.parametrize("switch", ["", "0"])
def test_a_wake_up_of_this_chat_goes_to_the_schedule_tool_only_while_it_is_listed(
    _floor_monkeypatch, switch
):
    """The text names the tool that starts the next turn in this chat, only where it exists."""
    from kiro_crew.mcp_tools.catalog import automation

    _floor_monkeypatch.setenv("KIROCREW_SCHEDULES", switch)
    text = next(t for t in _list_tools() if t["name"] == "cron_add")["description"]
    listed = "schedule" in {tool["name"] for tool in automation.advertised()}
    assert listed is (switch == "")
    assert ("goes to the `schedule` tool of kirocrew-core" in text) is listed
    # Asking to look at something again here, once or on a rhythm, is a wake-up too.
    for request in (
        "'remind me here'",
        "'check this again here tomorrow at 9 am'",
        "'look here again every morning'",
        "in any language",
        # A Bot's chat-app message is one more place to come back to.
        "or when a [Channel message] asks for it",
        "have the text name the conversation to send the reminder to",
        "and the thread to reply in if the message has one",
        "A notify_only reminder set from it only rings the dashboard's bell",
    ):
        assert (request in text) is listed
    assert "'schedule'. " in text and "Requires name + message" in text


def test_listing_the_tool_names_reads_no_config(_floor_monkeypatch):
    """The gateway lists the names on its event loop, where a config read blocks every chat."""
    from kiro_crew import mcp_cron_tool_list
    from kiro_crew.mcp_tools.catalog import automation

    def _refuse():
        raise AssertionError("the names asked whether `schedule` is listed")

    names = [tool["name"] for tool in _list_tools()]
    _floor_monkeypatch.setattr(automation, "advertised", _refuse)
    assert mcp_cron_tool_list._list_tool_names() == names


def test_the_channel_description_does_not_promise_a_dashboard_chat_the_results():
    """A dashboard chat's agent job delivers to the bell and its own tab, not to the chat."""
    text = _cron_add_properties()["channel"]["description"]
    assert "If omitted, posts in the originating thread/DM." not in text
    assert "A job scheduled from a dashboard chat" in text
    assert "the dashboard bell and, by default, its own chat tab" in text
    assert "send_message(session='origin')" in text


def test_the_persistent_session_description_says_the_session_is_the_jobs_own():
    text = _cron_add_properties()["persistent_session"]["description"]
    assert "conversational reminders" not in text
    assert "not the chat that scheduled it" in text


def test_the_cron_instructions_keep_the_defaults_for_jobs_that_build_on_their_own_runs():
    assert "conversational reminders" not in CRON
    assert "jobs that build on their own earlier runs keep all three defaults" in CRON


def _reply(args: dict, **row: str) -> str:
    """cron_add's reply for *args* when the stored row holds an id, name, zone, schedule and *row*.

    The note reads cron_add's inputs, and from the row only the Bot add_job captured, so a
    mocked store row is enough.
    """
    every = {"kind": "every", "every_secs": 300, "cron_expr": None, "at_ts": None}
    fields = {"id": "abc12345", "name": "j", "timezone": "", "schedule": type("S", (), every)()}
    fields.update(row)
    with patch("kiro_crew.mcp_cron.CronService") as svc_cls:
        svc_cls.return_value.add_job.return_value = type("Row", (), fields)()
        reply = _call_tool_inner("cron_add", {"name": "j", "message": "m", "every": 300, **args})
    assert "Added job: abc12345" in reply
    return reply


# The command cases are about the reply, not native Windows' refusal of a command cron.
@pytest.mark.usefixtures("command_crons_run_here")
class TestTheReplyNamesWhereADashboardJobDelivers:
    """``cron_add`` from a dashboard chat says where the results go, since it is not that chat."""

    @pytest.fixture(autouse=True)
    def _dashboard_caller(self, _floor_monkeypatch, tmp_path):
        _floor_monkeypatch.setattr("kiro_crew.cron._DEFAULT_DIR", tmp_path)
        _floor_monkeypatch.setattr("kiro_crew.mcp_cron.config_dir", lambda: tmp_path)
        _floor_monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:chat-9")
        _floor_monkeypatch.delenv("KIROCREW_CHANNEL_ID", raising=False)

    def test_a_one_shot_agent_job_names_its_tab_the_bell_and_its_removal(self):
        result = _call_tool_inner(
            "cron_add", {"name": "repro-agent", "message": "ping", "delay": 120}
        )
        assert "Added job" in result
        assert (
            'go to its own chat tab "Cron: repro-agent" and the bell, not to this chat.' in result
        )
        assert "this one-time job removes itself, so cron_list no longer lists it." in result

    @pytest.mark.parametrize(
        ("args", "where"),
        [
            ({}, 'its own chat tab "Cron: j" and the bell'),
            (
                {"persistent_session": False, "new_chat_per_run": True},
                "a new chat tab for each run and the bell",
            ),
            ({"persistent_session": False}, "the bell"),
            ({"hide_in_chat": True}, "the bell"),
            ({"command": "echo hi"}, "the bell"),
            ({"notify_only": True}, "the bell"),
            # A Bot's chat gets only its agent jobs' results (note_cron_result).
            ({"command": "echo hi", "member_id": "mate-1"}, "the bell"),
            ({"notify_only": True, "member_id": "mate-1"}, "the bell"),
        ],
    )
    def test_each_kind_names_where_it_lands(self, args, where):
        reply = _reply(args)
        assert f" On the dashboard, this job's results go to {where}, not to this chat." in reply
        assert "this one-time job removes itself" not in reply

    # A Bot's agent job also reports to the Bot's chat; a silent job sends nothing.
    @pytest.mark.parametrize(
        ("args", "row"),
        [({"silent": True}, {}), ({"member_id": "mate-1"}, {"member_id": "mate-1"})],
    )
    def test_no_note_when_the_chat_gets_the_result_or_nothing_is_sent(self, args, row):
        assert "On the dashboard" not in _reply(args, **row)

    def test_a_job_whose_row_names_the_bot_the_creator_is_gets_no_note(self):
        """add_job records the creating Bot's member though cron_add named none."""
        assert "On the dashboard" not in _reply({}, member_id="mate-1")
        assert "On the dashboard" in _reply({"command": "echo hi"}, member_id="mate-1")

    def test_a_script_job_gets_no_note(self, _floor_monkeypatch):
        """A script's ``Done``/``Report`` message reaches the chat that scheduled it."""
        _floor_monkeypatch.setattr(
            "kiro_crew.mcp_cron.resolve_script_path", lambda spec: (spec, None)
        )
        _floor_monkeypatch.setattr("kiro_crew.mcp_cron._vet_script_file", lambda path: "")
        assert "On the dashboard" not in _reply({"script": "s.py:run"})

    def test_a_slack_thread_gets_no_note(self, _floor_monkeypatch):
        _floor_monkeypatch.setenv("KIROCREW_SESSION_KEY", "slack:1712793600.000100")
        assert "On the dashboard" not in _reply({})
