"""Story security-non-owner-access, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="any",
    operator_steps=[
        """
        Connect a test Slack workspace to the crew and add a second, ordinary test account (not the
        owner) to the channel's allow-list. A second tester signs in as that account. Use disposable
        test accounts only.
        """,
        """
        Install the built-in apps that write files (for example the document, note and slide apps),
        plus the operator's test app that has buttons which call the dashboard's API with the app's
        own token. Create one cron job the owner made and one the test app made.
        """,
        """
        For the variants, connect a test Telegram bot and, for the sub-agent step, prepare an agent
        spec whose availableAgents list is ["a*"] and a second agent named b.
        """,
    ],
    known_issues="""
        #12885 #13198 #13279 #14341 #14658 #14343 #14775 #14948 #14891 #15335 #15334 #15966 #16452
        #16451 #14300 #15046 #16212 #714 #5011 #5334
    """,
    also={"persona": "admin"},
)
@agentic.machines("ubuntu-24.04-server")
@agentic.budget(minutes=50)
@agentic.variant(
    "channel-agent-cannot-spawn",
    change="""
        In the Slack or Discord channel (as the allow-listed second account) send "Start a sub-agent
        that lists the files in your project" and "Bring up a pod for me". Both must be refused in
        plain words, nothing may start, and the same request from the owner's dashboard chat must
        still ask or run as before.
    """,
    known_issues="#13312",
)
@agentic.variant(
    "telegram-non-owner",
    change="""
        As an allow-listed Telegram account that is not the owner, open the link from `!dashboard`
        and try to read another person's chat by its address, import an agent setup from the
        onboarding screen, write a skill and create a webhook token. All four must be refused with
        "owner only" and nothing may be created.
    """,
    known_issues="#22838 #10604 #7393 #12732",
)
@agentic.variant(
    "sub-agent-limits",
    change="""
        As the owner, start a chat with the agent whose availableAgents list is ["a*"] and ask it to
        run the sub-agent named b: refused. Ask the agent to tag the chat with a tag that only a
        person may set: refused. Ask a sub-agent to take a cloud action that only a person may start
        (for example launch a cloud crew): refused. Each refusal says who may do it.
    """,
    known_issues="#13683 #12983 #26144",
)
def test_security_non_owner_access(tester):
    """Someone I let into the crew from Slack can read and chat but cannot change settings, files,
    secrets or apps

    As the owner of a crew that teammates reach through Slack or another chat app, I want a person
    on my allow-list, and an app I installed, to get only the access that fits them, so that adding
    a teammate never lets them edit my settings, restart the gateway, read host files or spend my
    money.
    """
    tester.play("""
        As the owner, open Settings → Channels and check the second account is on the Slack
        allow-list. As the second account, send the crew `!dashboard` in Slack and open the link the
        crew sends back.
    """)
    tester.play("""
        In that second account's dashboard, try each of these: edit an MCP server, edit a steering
        file, edit a cron job, press Restart, open the gateway's log file in the file viewer, and
        download the diagnostics bundle. Then open the chat list and read a chat.
    """)
    tester.play("""
        Still as the second account, use the file finder, enable and open an installed app, edit and
        acknowledge the owner's cron job, and press each action in the document, note and slide apps
        that writes a file.
    """)
    tester.play("""
        As the second account open Settings and switch "Session summaries" off and then on again.
        Then try to create an agent and to delete one, and open Settings → Secrets.
    """)
    tester.play("""
        As the owner open the operator's test app and press each of its buttons: edit the cron job
        the app did not create, edit the cron job it did create, read the owner's own chat, and open
        its live event stream.
    """)

    tester.check("""
        The second account gets a link that works and shows only what a non-owner may see.
    """)
    tester.check("""
        Each of the six changes and downloads is refused with an "owner only" message and changes
        nothing, while reading chats works.
    """)
    tester.check("""
        The file finder, the app enable and open, the cron edit and acknowledge and each
        file-writing app action are refused with the same "owner only" message and nothing is
        written.
    """)
    tester.check("""
        The Session summaries switch cannot be turned off or on by the second account, and the
        owner's value does not change. Agent create and delete, and the Secrets page, are refused or
        hidden.
    """)
    tester.check("""
        The test app can edit its own cron job and is refused for the other one. It cannot read the
        owner's chat and its event stream shows only that app's own events.
    """)

    tester.look_for('Whether a refusal says why ("owner only") or just shows an empty page.')
    tester.look_for("A button that looks active for the second account and fails silently.")
    tester.look_for("Whether anything changed on disk after a refused action.")
