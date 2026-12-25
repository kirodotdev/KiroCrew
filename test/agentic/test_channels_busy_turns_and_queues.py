"""Story channels-busy-turns-and-queues, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        "Use the Telegram test bot and two Telegram test accounts on a phone or Telegram Desktop.",
        "Use the Discord test server, its test bot and two Discord test accounts.",
        "Use the Teams and Webex test tenants with two test users each.",
    ],
    known_issues="#953 #1100 #8913 #10047 #12187 #12651 #13270 #16195 #16216 #21829 #23814 #23916",
)
@linux
@agentic.budget(minutes=40)
@agentic.variant(
    "kas-compact",
    change="""
        On the KAS backend, send /compact in Slack and Discord. Each must reply quickly that it is
        not supported.
    """,
    known_issues="#8167",
)
@agentic.variant(
    "subagent-approval-in-channel",
    change="""
        From Discord and from Telegram, ask for work that spawns a subagent needing approval.
        Approve or Deny appears in that channel and a quick press works; a channel that was denied
        gets no prompt.
    """,
    known_issues="#9242 #13454 #13503 #13553",
)
def test_channels_busy_turns_and_queues(tester):
    """Several people and channels message one busy agent and everyone is answered once

    As a team sharing one crew across chat apps, I want messages that arrive while the agent is busy
    to be queued and acknowledged once, and each person answered in their own chat, so that nobody
    is ignored or answered twice.
    """
    tester.play("""
        Start a long dashboard turn in a session bound to Telegram, Discord, Teams and Webex; queue
        a message from each app while it runs.
    """)
    tester.play("""
        Set dm_scope=unified on Teams, Telegram and Discord; have users A and B message during one
        turn; A sends /stop.
    """)
    tester.play("""
        Send a message on Slack, Discord, Telegram and Teams while the gateway is stopping for an
        update; start it again.
    """)
    tester.play("""
        Send /compact in Slack, Discord and Telegram; make /compact fail on WhatsApp and Teams.
    """)

    tester.check("Each queued message is acknowledged once, with no re-announce.")
    tester.check("""
        Each user is answered in their own chat under their own name, and B is still answered after
        A's /stop.
    """)
    tester.check("""
        The messages are processed after restart with a notice; the Slack replay uses the original
        message.
    """)
    tester.check("""
        Compaction works and auto-compact is announced; a failure says it failed, with the reason.
    """)

    tester.look_for("Duplicate replies after the restart.")
