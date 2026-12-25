"""Story channels-manage-and-approve, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        """
        Sign in to the test Slack workspace with its test member accounts (an owner and a second,
        non-owner member) when the story needs Slack's own pages.
        """,
    ],
    known_issues="#1096 #3006 #5230 #5233 #5248 #11986 #27323",
    also={"persona": "admin"},
)
@linux
@agentic.budget(minutes=25)
@agentic.variant(
    "denied-by-governance",
    change="""
        Apply a governance policy that denies one channel and restart. The channel is not started,
        and Settings says why.
    """,
    known_issues="#593",
)
def test_channels_manage_and_approve(tester):
    """Manage channel connections and answer approvals from the Channels page

    As the owner of several channel connections, I want to pause, reconnect, file and limit them,
    and to answer channel approvals with clear trust choices, so that I control where my agent talks
    and what it may do there.
    """
    tester.play("On the Channels page open an approval card's trust menu.")
    tester.play("Stop the gateway and click Approve on a stale channel card.")
    tester.play("Disconnect a channel row, chat in that channel, then reconnect it.")
    tester.play("Set session_folder for a channel that already has chats, then start a new one.")
    tester.play("Add channels (or agents) until you pass the cap.")

    tester.check("The menu offers channel-wide trust (saved) and per-command tiers.")
    tester.check("An error is shown and the card returns to pending.")
    tester.check("""
        While disconnected output stops but the binding is kept; it resumes on reconnect.
    """)
    tester.check("New and existing sessions of that channel are filed in the folder.")
    tester.check("Going past the cap returns 409 (not 429) with a clear message.")
