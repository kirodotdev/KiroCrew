"""Story firstrun-messaging-channel-first, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_and_mac


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        """
        Sign in to the test Slack workspace with its test member account when the agent reaches
        Slack's pages, and approve the app install if the workspace asks for approval.
        """,
        "Complete any check on Slack's pages (an emailed code, a captcha) that the agent cannot.",
    ],
    known_issues="#30491",
    also={"persona": "new-user"},
)
@linux_and_mac
@agentic.budget(minutes=45)
@agentic.variant(
    "discord",
    change="""
        Connect Discord instead, for direct messages only. Create the bot in the Discord Developer
        Portal the way the Discord guide says, paste its token and your Discord user ID in Settings
        → Messaging Channels → Discord, then send the same two messages to the bot in a direct
        message. The operator signs in to a Discord test account.
    """,
)
@agentic.variant(
    "cli-setup-slack",
    change="""
        Never open the dashboard. Follow the Slack setup guide's manifest path in a terminal
        (`kirocrew manifest --url`, then `kirocrew setup --slack`), start the gateway, and send the
        two messages in Slack. The terminal steps must be enough on their own, and `kirocrew doctor`
        must agree that Slack is connected.
    """,
)
@agentic.variant(
    "not-signed-in",
    change="""
        Kiro Crew is installed but nobody has signed in yet. Connect Slack, then send the first
        direct message. The reply must say the crew is not signed in yet and give the owner a way to
        sign in from where they are, never an error or silence. Once signed in, the next message
        gets a real reply.
    """,
    preconditions={"machine": "crew-installed"},
    known_issues="#26042",
)
@agentic.variant(
    "docker-env-tokens",
    change="""
        A server install with no dashboard at all. Start the Docker image the way the Docker guide
        says, passing the Slack bot token, app token and owner member ID as the environment
        variables its Configuration table names, sign the agent in as its first-run setup says, and
        send the two messages in Slack. The container log and Slack must make it clear when the
        channel is connected.
    """,
    machines=["ubuntu-24.04-server"],
)
@agentic.variant(
    "private-channel-and-old-install",
    change="""
        After connecting, invite the bot to a private channel and track that channel from the Slack
        page; a message there must reach the agent. Then connect a Slack app installed from an older
        manifest that lacks a newer scope: the Slack page must show a scope warning.
    """,
    known_issues="#3217 #3224 #3336",
)
@agentic.variant(
    "discord-typing-indicator",
    change="""
        Connect Discord as in the discord variant and DM the bot. Discord must show the bot typing
        straight away, and then the reply arrives.
    """,
    known_issues="#1193",
)
@agentic.variant(
    "edit-tokens-in-env-file",
    change="""
        With Telegram and Slack both connected, edit the Telegram token in $KIROCREW_HOME/.env (swap
        to a second test bot's token). Telegram must reconnect with no restart. Edit the Slack token
        the same way: the log must say to run kirocrew restart.
    """,
    known_issues="#23836",
)
@agentic.variant(
    "bad-token-and-no-owner",
    change="""
        Save a Slack bot token with one character changed, then open the System page: the Slack
        badge must show not connected. Then set both valid tokens but leave the owner member ID
        empty, and open System → Services: the Slack row must say why it is not connected (no
        owner).
    """,
    known_issues="#2637 #30492",
)
@agentic.variant(
    "cli-setup-details",
    change="""
        Run kirocrew setup --agent-only --slack, then kirocrew manifest --url, then download the
        manifest. setup must print its warning, the manifest URL must be a real working link, and
        the manifest's slash command must be /kirocrew-<name> with at most 32 characters.
    """,
    known_issues="#2423 #2725 #18550",
)
@agentic.variant(
    "channel-first-extra-checks",
    change="""
        Run the main steps, then also do these. Step 1: Look at the Settings tab list and note the
        name of the tab that holds Slack. Step 2: Reload the Slack page after saving and look at
        each secret field; then open $KIROCREW_HOME/.env in a text viewer. Step 3: In the Slack
        direct message, ask for a task that needs several tools, for example "Look at the files in
        my home folder, count them by type, and give me a table." Step 4: Open the dashboard within
        30 s of a new Slack message, watch the Slack conversation while the agent answers the next
        Slack message, then close the tab, send one more Slack message and open the dashboard again.
        Check 1: The Settings tab is named "Messaging Channels". Check 2: After reload every Slack
        secret is write-only (masked); .env holds a secret:// reference, not the token. Check 3: The
        tool-heavy reply stays one Slack message: tool steps fold into a step card and only the
        final answer is posted. Check 4: The Slack conversation shows in the dashboard within 30 s
        with the Slack brand mark, the transcript streams live in order, and after the tab was
        closed the new Slack message brings the conversation back.
    """,
    known_issues="#808 #1112 #1366 #1539 #9153 #9260 #12626 #19239 #22785 #22820",
)
def test_firstrun_messaging_channel_first(tester):
    """Connect Slack first and talk to the agent there before using the dashboard chat

    As someone who lives in Slack, I want to connect Kiro Crew to Slack straight after installing it
    and have my first conversation there, so that my agent is where I already work without my ever
    opening the dashboard chat.
    """
    tester.play("""
        Open the dashboard and go straight to Settings → Messaging Channels → Slack. If a first-run
        screen is in the way, skip or close it and note what it said; do not open a chat.
    """)
    tester.play("""
        Follow the page to create the Slack app from its manifest in the test workspace, install it
        to the workspace, and paste the bot token, the app-level token and your Slack member ID
        where the page asks. Save.
    """)
    tester.play("Do whatever the page says next to connect, until it shows Slack as connected.")
    tester.play("""
        In Slack, open the app's direct message and send "Say hello and tell me one thing you can do
        for me." Wait for the reply.
    """)
    tester.play('In the same direct message, send "What did I just ask you?"')
    tester.play("""
        Now open the dashboard chat for the first time. Look for the Slack conversation, and go
        through any first-run screens it shows.
    """)

    tester.check("""
        The Slack page explains each value it asks for and where to find it in Slack, and saving
        checks the tokens and names the one that is wrong or missing.
    """)
    tester.check("""
        Slack connects without editing a file or opening a terminal; if a restart is needed, the
        page offers it.
    """)
    tester.check("""
        The first direct message gets a real reply within 60 s, with no setup, sign-in or error text
        the user was not already told about.
    """)
    tester.check("The follow-up reply shows the agent kept the conversation.")
    tester.check("""
        Opening the dashboard afterwards shows the Slack conversation or says where it is, and the
        first-run screens appear once and do not treat the user as if they had never talked to the
        agent.
    """)
    tester.check("""
        Nothing posted in Slack contains a traceback, an internal id, or a dashboard link anywhere
        but the owner's direct message.
    """)

    tester.look_for("""
        Today the Slack page can say "Tokens are saved but not yet active. Restart the gateway to
        connect." - check whether the dashboard offers that restart or sends the user to a terminal.
    """)
    tester.look_for("""
        The Slack guide says setting the owner member ID invalidates existing dashboard sessions;
        whether the dashboard the user is in shows a sign-in banner after Save, and whether its
        advice works.
    """)
    tester.look_for("""
        Whether the first mate's welcome or a first-run question turns up in Slack instead of the
        dashboard.
    """)
    tester.look_for("""
        Time from opening the Slack page to the first reply in Slack, and how much of it was spent
        on Slack's own pages.
    """)
