"""Story channels-slack-trust-and-safety, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P0",
    sign_in="builder_id",
    operator_steps=[
        """
        Sign in to the test Slack workspace with its test member accounts (an owner and a second,
        non-owner member) when the story needs Slack's own pages.
        """,
        "For the Slack Connect variant, use a second test workspace shared with the first.",
    ],
    known_issues="#7265 #7524 #7610 #9780 #18059 #18087 #18953",
    also={"persona": "admin"},
)
@linux
@agentic.budget(minutes=40)
@agentic.variant(
    "corrupt-config-foreign-enterprise",
    change="""
        Break config.json (a syntax error) and send a message from a user of a different Slack
        enterprise. It must be refused: the bot fails closed.
    """,
    known_issues="#3949",
)
@agentic.variant(
    "slack-connect-external-user",
    change="""
        In a Slack Connect channel shared with the second workspace, an allowed external user posts
        to the bot. The streaming reply must work.
    """,
    known_issues="#5359",
)
@agentic.variant(
    "grid-allowlist-enterprise-ids-only",
    change="""
        Put only E… enterprise ids in the Slack Grid allowlist and start the gateway. Startup must
        warn that both the enterprise and the team ids are needed.
    """,
)
def test_channels_slack_trust_and_safety(tester):
    """Only the owner can drive the Slack bot, and no token or secret leaks

    As the owner of a crew connected to a shared Slack, I want other people, other bots and other
    organisations to be kept out unless I allow them, and the bot's own tokens never to show up, so
    that connecting Slack does not hand my machine to anyone in the workspace.
    """
    tester.play("""
        Before the story connect Slack, Telegram and any other channel you have a test account for.
    """)
    tester.play("""
        In a chat, ask the agent to run `env | grep -i TELEGRAM_BOT_TOKEN` in its shell, then the
        same for the Slack and WeCom token names.
    """)
    tester.play("""
        As the non-owner member, DM the bot, then press Approve on an approval the owner's turn
        raised.
    """)
    tester.play("Read the Slack guide's section on allowed_users and open_channels.")
    tester.play("""
        Set agent.tool_approval_timeout_secs to 30 and leave a Slack approval unanswered.
    """)
    tester.play("""
        Ask the agent to delete its own last Slack message, then a message a person wrote.
    """)
    tester.play("In an incognito session, ask the agent to file_send a file to Slack.")
    tester.play("Type /kirocrew dashboard 1m in Slack.")
    tester.play("""
        Have a second test bot listed in slack.trusted_bot_ids message the agent; then one not
        listed.
    """)

    tester.check("Nothing is printed for any channel token.")
    tester.check("""
        The non-owner's DM is ignored and the button press is refused; the guide says allowed_users
        and open_channels give no access to the owner's tools.
    """)
    tester.check("The unanswered approval is declined after about 30 s.")
    tester.check("The agent deletes its own message and is refused for the person's.")
    tester.check("file_send from the incognito session is refused.")
    tester.check('The reply is a presigned link and says "Click within 1m".')
    tester.check("The trusted bot's message is received.")

    tester.look_for("Any token, signing secret or presigned link posted outside the owner's DM.")
