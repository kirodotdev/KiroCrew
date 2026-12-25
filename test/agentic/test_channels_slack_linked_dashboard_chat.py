"""Story channels-slack-linked-dashboard-chat, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_and_mac


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    operator_steps=[
        """
        Sign in to the test Slack workspace with its test member accounts (an owner and a second,
        non-owner member) when the story needs Slack's own pages.
        """,
    ],
    known_issues="#1536 #1688 #2826 #9129 #16114 #18426 #19008 #19026 #21758 #22254 #23050 #23111",
)
@linux_and_mac
@agentic.budget(minutes=50)
@agentic.variant(
    "auto-link-sessions",
    change="""
        Turn on slack.auto_link_sessions. Send the first message in a new dashboard chat: a thread
        must open in the owner DM with the first prompt and "Session connected automatically from
        the dashboard." A second message, a cron, a subagent, an app session and an incognito
        session must make no new thread.
    """,
    known_issues="#15338",
)
@agentic.variant(
    "agent-override-reroute",
    change="""
        Link a Slack thread to a dashboard session that has an agent override, then reroute the
        thread. The override must be kept.
    """,
    known_issues="#8340",
)
def test_channels_slack_linked_dashboard_chat(tester):
    """Link a dashboard chat to Slack and keep both sides in step

    As someone who starts work in the dashboard and follows it from Slack, I want a linked chat to
    mirror the full answer, carry approvals, and unlink cleanly, so that I can switch between the
    two without missing or doubling anything.
    """
    tester.play("""
        Before the story connect Slack (bot token, app token, owner member ID) to the signed-in
        crew.
    """)
    tester.play("""
        In a dashboard chat that has injected context (for example a pinned file), link the chat to
        Slack from the chat's menu.
    """)
    tester.play("""
        Ask a question that makes the agent answer, call a tool, then answer again and end with
        [OPTIONS: Yes | No].
    """)
    tester.play("""
        Type a prompt in the linked dashboard chat; then let a scheduled job and a wake run in the
        same chat.
    """)
    tester.play("""
        Ask for something that needs a tool approval and answer it with Approve in the Slack thread.
    """)
    tester.play('While a turn runs, look at the Slack "Working…" block.')
    tester.play("""
        Make the model backend go silent mid-turn (block it with a firewall rule for 2 minutes),
        then lift the block and send another message.
    """)
    tester.play("""
        Ask the agent to send_message to Slack with include_session_link: true; press the button
        within 5 minutes, and again after 5 minutes.
    """)
    tester.play("Post a link to a private Slack thread in a dashboard chat and look at its chip.")
    tester.play("Link Slack thread X to session B while it is linked to session A, and post in X.")
    tester.play("""
        Unlink the chat from Slack, chat in the dashboard, then reply in the old Slack thread.
    """)
    tester.play("In Slack type !unlink and then !session resume.")

    tester.check("""
        Slack shows only readable text from the injected context, and the new thread is seeded with
        the full history.
    """)
    tester.check("""
        The full answer is mirrored: every segment, the OPTIONS trailer as buttons, and a paragraph
        break where the tool sat.
    """)
    tester.check("""
        Only the human-typed prompt is echoed to Slack; the cron and wake turns post no prompt and
        no Thinking line.
    """)
    tester.check("Approve in Slack resolves the dashboard's prompt.")
    tester.check("The Working… block has a Link to Dashboard.")
    tester.check("""
        The silent backend gives an error reply instead of a half reply, and the next message gets a
        fresh runtime.
    """)
    tester.check("""
        Within 5 minutes the button opens the session; after that it opens the sign-in page.
    """)
    tester.check('The private thread chip shows the Slack domain, not "Sign in…".')
    tester.check("Only session B owns thread X after the relink.")
    tester.check("After unlink nothing is mirrored, and the old-thread reply does not re-link it.")
    tester.check("!unlink then !session resume causes no conflict.")

    tester.look_for("""
        Any reply posted twice, or any dashboard-only text (tool output, internal ids) posted to
        Slack.
    """)
