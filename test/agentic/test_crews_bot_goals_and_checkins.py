"""Story crews-bot-goals-and-checkins, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P1",
    sign_in="idc",
    operator_steps=[
        """
        Before the story, make a Bot "Scout" with Heartbeat off and no goal, and a Bot "Atlas" with
        a goal that has two milestones, a check-in and a report.
        """,
        """
        Before the last step, give a Bot "Nova" one open question for you, one Needs-you card and
        one worker that is still running, and leave it alone for more than 30 minutes.
        """,
    ],
    known_issues="#23280 #26003 #21172 #19539 #25384 #18651 #23847 #23829 #20422",
)
@linux
@agentic.budget(minutes=60)
@agentic.variant(
    "goal-while-heartbeat-on",
    change="""
        Turn Heartbeat on first and then ask for a goal. The goal card must not show a Heartbeat
        checkbox at all, and accepting must leave the interval unchanged.
    """,
)
@agentic.variant(
    "heartbeat-after-gateway-restart",
    change="""
        Turn Heartbeat on at 30 minutes, restart the gateway and wait for the interval. The Bot must
        still wake once per interval, not twice and not never.
    """,
)
def test_crews_bot_goals_and_checkins(tester):
    """I give my Bot a goal, let it check in on its own, and it only speaks when there is something
    to say

    As a user who wants a Bot to keep working on a goal, I want to set the goal in the chat, choose
    whether it checks in, and come back to a short, useful message, so that the Bot helps without
    filling my chat with noise.
    """
    tester.play("""
        Open Scout's profile and its Goals tab, press Create a goal, and look at the message the
        modal sends into the chat. Wait for Scout to answer.
    """)
    tester.play("""
        With Scout's Heartbeat off, ask Scout to track "Tidy my downloads folder every week". Read
        its goal card, especially the Heartbeat checkbox, and accept the card with the box checked.
        Then look at Scout's Heartbeat setting.
    """)
    tester.play("""
        Press Undo on that goal card and watch what is undone first. Then turn Heartbeat off, ask
        for a second goal ("Summarise my open tabs"), uncheck the Heartbeat box on the card and
        accept. Ask for a third goal and look at whether the card offers Heartbeat again. Look for
        any second card about check-ins.
    """)
    tester.play("""
        Make a new Bot "Pebble" and read its Heartbeat setting before touching it. Then turn
        Heartbeat on at 30 minutes and leave the dashboard open on another page for 35 minutes.
    """)
    tester.play("Open the profile Goals tab for Atlas.")
    tester.play("""
        Leave Atlas on its patrol through one wake in which nothing new has happened (no new files,
        no new messages), then open its chat.
    """)
    tester.play('Come back to the Bot "Nova" after more than 30 minutes away and open its chat.')

    tester.check("""
        The modal puts an opener message into the chat and Scout answers it by proposing a goal
        card; the Goals tab no longer shows an "Add something to track" row.
    """)
    tester.check("""
        The goal card has a Heartbeat checkbox that is already ticked while Heartbeat is off;
        accepting the card turns Heartbeat on for Scout.
    """)
    tester.check("""
        Undo turns Heartbeat off first, before the goal is removed; after an unticked accept the
        third goal card no longer offers Heartbeat, and no second check-ins card appears at any
        point.
    """)
    tester.check("""
        Pebble starts with Heartbeat off and a default interval of 60 minutes; after turning it on
        at 30 minutes it wakes in its own chat thread about 30 minutes later.
    """)
    tester.check("Atlas's Goals tab shows its milestones, its check-ins and its reports.")
    tester.check("A wake with nothing new posts no text in the chat.")
    tester.check("""
        Nova greets the user with one message bubble at the end of the chat that says what it asked,
        what moved, what needs the user and which workers are still open, and no "Recap" card is
        shown.
    """)

    tester.look_for('An empty "nothing to report" line after each quiet wake.')
    tester.look_for("""
        A goal card whose Heartbeat checkbox disagrees with the actual Heartbeat setting.
    """)
