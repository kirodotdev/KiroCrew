"""A fact a conductor and its worker must both work from: who typed a message.

A message a person types in a worker's own chat changes the item: the worker reports
it, and the conductor keeps it instead of putting the old content back.
"""

from __future__ import annotations

import pytest

from kiro_crew import agent
from kiro_crew.agent_materialization.worker_agent import worker_prompt
from kiro_crew.agent_parts import spec_prompts
from kiro_crew.dashboard.session_control_parts import session_messaging


def _flat(text: str) -> str:
    return " ".join(text.split())


@pytest.fixture(params=["root", "shared"])
def conductor(request) -> str:
    """The conductor's own charter, and the rules a Bot and the team lead render."""
    if request.param == "root":
        return _flat(agent._CONDUCTOR_SYSTEM_PROMPT)
    return _flat(spec_prompts._SHARED_CONDUCTOR_RULES_BLOCK)


def test_a_conductor_keeps_what_the_person_asked_its_worker_for(conductor):
    """Read before a ``done`` result is sent back: that is where the change was undone."""
    assert "before you have it redone, read the worker's chat (`session_read_message`)" in conductor
    assert "A `user` line there that does not open with `[` was typed by the person" in conductor
    assert "keep what it asked for, and tell the person the result as it now is" in conductor
    assert "Never correct what a `user` line that does not open with `[` asked for" in conductor


def test_a_worker_does_and_reports_what_the_person_typed():
    prompt = _flat(worker_prompt())
    assert "One that does not open with `[` was typed by the person" in prompt
    assert "do it, even after `done`, and report again" in prompt
    assert "When the person changed the item in this chat, `summary` says so" in prompt


def test_every_message_another_session_sends_opens_with_the_bracket_the_rules_name():
    assert session_messaging._SEND_PROVENANCE.startswith("[")
    assert session_messaging._QUOTED_PROVENANCE.startswith("[")
