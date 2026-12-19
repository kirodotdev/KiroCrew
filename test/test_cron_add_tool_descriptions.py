"""The ``cron_add`` tool describes what its ``command`` and ``timeout`` really do.

A command job runs ``job.command`` as written: the gateway never hands the job's
``message`` to it (``slack/gateway_runtime/cron_exec.py`` calls
``run_command_sandboxed`` with the command text and no message). And the tool's
own schema bounds ``timeout``, so the description states that range, read from
``CRON_ADD_SCHEMA`` here so the two cannot drift.
"""

from __future__ import annotations

import inspect

from kiro_crew.cron_script import run_command_sandboxed
from kiro_crew.mcp_cron_tool_list import _list_tools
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
