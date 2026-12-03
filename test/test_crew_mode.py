"""Crew Mode: the conductor prompt.

Crew Mode is a UI over the existing ``kirocrew-conductor``: a chat with the
switch on simply runs on that agent, so there is no Crew Mode field on chat
creation or in config. This file pins the prompt section a person sees.
"""

from __future__ import annotations


def test_conductor_prompt_carries_the_intro_and_the_task_board() -> None:
    from kiro_crew import agent

    prompt = agent._CONDUCTOR_SYSTEM_PROMPT
    section = prompt.split("## Talking to the person", 1)[1].split("## If a conductor", 1)[0]
    assert "Conductor mode" in section
    assert "I'm your Conductor" in section
    assert '"Needs you" comes FIRST' in section
    assert "Task board" in section
    # A child conductor reports to its parent through work_report, not widgets.
    assert "when a conductor dispatched you" in section
    # Widgets are dashboard-only; channels and scheduled runs get plain text.
    assert "Widgets are for the dashboard chat only" in section


def test_a_channel_report_is_short_and_its_board_is_a_plain_list() -> None:
    """A messaging channel gets a milestone report of one to three lines and the task
    board as a plain list. When the board shows stays with the rules every surface has."""
    from kiro_crew import agent

    section = dict(agent._CONDUCTOR_PROMPT_SECTIONS)["talking_to_the_person"]
    words = " ".join(section.split())
    _, found, rule = words.partition("**In a messaging channel, a report is short.**")
    assert found, "the channel rule is missing from the section"
    rule = rule.partition("**In the dashboard chat")[0]
    # A chat born in a channel thread: every reply, a wake's and a worker report's too.
    assert "Every reply of a chat that began in a channel thread is read in that thread" in rule
    assert "a patrol wake's and a worker report's included" in rule
    assert "even when that turn's `[RUNTIME]` line names the dashboard" in rule
    assert '"Needs you" first whenever anything waits on the person' in rule
    assert "one to three short lines on what changed and what happens next" in rule
    assert "there as a plain list after those lines, one short line per task" in rule
    # The channel rule sets the board's form only: the rules below still say when it shows.
    assert "Every reply the rules below give a task board still gets it" in rule
    assert "only when" not in rule
    assert "in every reply but the one line a patrol wake with no milestone gets" in words
    # A scheduled run is not a channel thread: it keeps the same content as plain text.
    assert "scheduled" not in rule
    assert "In a messaging channel or a scheduled run, give the same content as short" in words
    # The dashboard chat keeps its widgets and its board in every reply.
    assert "When the `[RUNTIME]` line names the dashboard, use the widgets below." in words
    assert "**Otherwise, show the task board in this chat**, in every reply but the one" in words
    # A Dashboard tab that shows the board still means no second board in the chat.
    assert "**When your Dashboard tab already shows the board, do not write a board.**" in words
    # A conductor that another conductor dispatched still skips the board.
    assert "Skip the introduction and the board below when a conductor dispatched you" in words
