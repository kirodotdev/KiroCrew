"""Story teams-ssm-invite-join, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="idc",
    preconditions={
        "build": """
            0.14.0 nightly on the host: 0.14.0.dev20261116061021 or a later 0.14.0 nightly. The
            teammate needs no Kiro Crew for this path.
        """,
        "connection": """
            AWS SSM Shared Crew invite on port 5477 (dashboard.shared_crew.ssm_port); no Kiro relay
        """,
        "host": """
            The shared Crew's host, an SSM managed node whose SSM Agent is Online. Kiro Crew
            running, signed in to Kiro by the owner, first run finished, Shared Crew preview off.
        """,
        "teammate": """
            The teammate's laptop. A browser, AWS CLI v2, the Session Manager plugin, and a staged
            profile that may only start a Session Manager session on the host with the
            Kiro-Crew-Shared-Crew-5477 document.
        """,
        "owner_login": "the owner's Identity Center user, whose Kiro profile can run chats",
        "teammate_login": """
            none in Kiro; the teammate is named by the invite and reaches AWS with the staged
            teammate profile
        """,
    },
    operator_steps=[
        """
        Before the story, check in Systems Manager that the host is a managed node whose SSM Agent
        is Online, and that your AWS account holds the Kiro-Crew-Shared-Crew-5477 Session document
        and the teammate profile's policy as the remote-and-mobile guide gives them ("The Session
        document").
        """,
        """
        Before the story, on the host: install the 0.14.0 nightly with the one-line install pinned
        to it, sign the Crew in to Kiro as the owner, and finish the first run.
        """,
        """
        When the owner copies the invite message, hand it to the teammate's machine as one colleague
        would send it to another. Never paste the invite link into the report.
        """,
    ],
    known_issues="#37516 #37517",
    also={"placement": "remote-ssm"},
)
@agentic.machines("ubuntu-24.04-desktop-ssm", "laptop-linux-teammate-aws")
@agentic.budget(minutes=40)
@agentic.variant(
    "windows-teammate",
    change="""
        The teammate's laptop is Windows 11. The command in the invite message must run in Windows
        PowerShell as printed, and its plugin link must lead to AWS's Windows installer.
    """,
    machines=["ubuntu-24.04-desktop-ssm", "laptop-windows-teammate-aws"],
)
@agentic.variant(
    "ssm-port-taken",
    change="""
        Before the owner turns on the SSM switch, another program listens on 127.0.0.1:5477 on the
        host. After the restart the AWS SSM view must say the port is in use ("The SSM port is
        already in use." is today's copy) and how to choose another one, and must not make a link
        nobody can open. Recover in place by choosing another port as it says.
    """,
)
@agentic.variant(
    "teammate-has-no-plugin",
    change="""
        Before the story the Session Manager plugin is removed from the teammate's laptop, so the
        invite's command fails. The message's own guide link must get the teammate to AWS's
        installer, and after installing it the same command and link work with no new invite.
    """,
)
@agentic.variant(
    "link-not-copied",
    change="""
        At step 3 the owner selects Make link and closes the dialog without copying the message.
        People must list that invite under Invites, dated, saying its link will not be shown again
        ("Link not shown again" is today's copy), with a way to remove it, and removing it then
        making a new invite works as in the default. Nothing says the first link was sent or used.
    """,
)
@agentic.variant(
    "host-restarts",
    change="""
        After step 6 the owner restarts Kiro Crew on the host (`kirocrew restart`). Once the gateway
        is back, the teammate's open page reconnects by itself, or after one reload, with no new
        invite, as the same person in People, and their chat is still there. If the port forward
        dropped, starting it again with the same command is all it takes.
    """,
)
def test_teams_ssm_invite_join(tester):
    """I invite a teammate to my Crew over AWS SSM, and they open it on port 5477

    As the owner of a Crew on an EC2 desktop that my teammates already reach with Session Manager, I
    want to send a teammate one invite that forwards the Crew's shared port and opens it, so that
    they work in my Crew as themselves, with no SSH key, no dashboard token and no other access to
    the machine.
    """
    tester.play("""
        As the owner, on the host, turn on Shared Crew in Settings → Developer → Feature previews
        and restart when it asks.
    """)
    tester.play("""
        Open Settings → People, then Advanced. Turn on "Let teammates join over AWS SSM", and
        restart as it says.
    """)
    tester.play("""
        In People, select Invite… and open the AWS SSM view. Read its status line. Type "Teammate"
        as the name, select Make link, answer the confirmation, and copy the invite message.
    """)
    tester.play("""
        As the teammate, on the laptop, read the message. Run its command in a terminal with your
        AWS profile and leave it running, then open its link in the browser.
    """)
    tester.play("""
        As the teammate, start a chat and send "Say hello and tell me the name of the machine you
        are running on."
    """)
    tester.play("""
        As the owner, open People and the sessions list, and read how the teammate is named.
    """)
    tester.play("""
        As the teammate, close the browser and stop the forward. Start the forward again with the
        same command and open http://localhost:5477/ without the invite.
    """)
    tester.play("""
        As the owner, remove the teammate in People. As the teammate, send another message, then
        reload the page.
    """)

    tester.check("""
        The AWS SSM view says the link is ready on this machine ("Ready on" and the node) or, when
        it cannot start, why and what to do, with a link to the guide.
    """)
    tester.check("""
        Before the first invite, a confirmation ("Share this Crew?") says who will be able to open
        the Crew and how to stop sharing. The link is then shown once, with a clear note to copy it
        now.
    """)
    tester.check("""
        The invite message holds everything the teammate needs: the one command that forwards port
        5477, the link to open, and where to get the AWS CLI and the Session Manager plugin.
    """)
    tester.check("""
        The command runs as printed with the teammate's profile, the link opens the Crew within 10 s
        of the forward being up, and the invite no longer shows in the browser's address bar.
    """)
    tester.check("""
        The teammate lands on the Crew's dashboard, never on the owner's first-run screens (Privacy,
        import, customize), and is never offered owner-only settings that then fail.
    """)
    tester.check("""
        The first reply arrives within 60 s. The owner sees the teammate by the name given in the
        invite, on the session and in People, and the teammate is never shown as the owner.
    """)
    tester.check("""
        Opening the plain address again after restarting the forward gets the teammate back in
        without a new invite.
    """)
    tester.check("""
        After the owner removes the teammate, the teammate's next request is refused within about 15
        s, with a page that says their invite was removed, not a blank page or a raw error.
    """)
    tester.check("""
        Wherever either side says how the teammate reaches the Crew (the teammate's pages, the
        owner's People and sessions list), it names the AWS SSM invite and its port forward, never
        the Kiro relay.
    """)

    tester.look_for("""
        Today the message's lines read "1. Forward the port: <command>" and "2. Open Crew: <url>",
        and the link note reads "Shown once. Copy it now."; record whether the teammate needed the
        guide.
    """)
    tester.look_for("""
        The two restarts the owner needs (Feature previews, then the SSM switch), and whether each
        says so before the switch is flipped.
    """)
    tester.look_for("""
        #37516 is fixed in this build by #37517: a first-run screen for the SSM teammate is a
        regression of that fix.
    """)
    tester.look_for("""
        What the teammate sees right after the removal (describe the page, never the invite).
    """)
