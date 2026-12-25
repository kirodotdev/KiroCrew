"""Story teams-relay-bot-dashboard, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P0",
    sign_in="idc",
    preconditions={
        "build": """
            0.14.0 nightly on both machines: 0.14.0.dev20261116061021 (desktop app
            0.14.0-nightly.20261116t061021) or a later 0.14.0 nightly
        """,
        "connection": "Kiro Relay",
        "host": """
            The shared Crew's host. Kiro Crew running, signed in to Kiro with a test identity whose
            Kiro profile can run chats, first run finished, Remote Control on and connected to the
            Kiro relay as the team's Shared Crew, Shared Crew preview on, and no Bot named
            Scoreboard yet.
        """,
        "viewer": """
            The teammate's own machine. The Kiro Crew desktop app installed, signed in to Kiro as
            the teammate, and the team's Shared Crew listed online under Shared Crews.
        """,
        "owner_login": "the owner's Identity Center user",
        "teammate_login": "the teammate's Identity Center user, a member of the Shared Crew",
    },
    operator_steps=[
        """
        Before the story: a Shared Crew with two members, its owner and the teammate, set up as
        https://kiro.dev/docs/crew/shared-crews/ says, with its host online and its first run
        finished.
        """,
        """
        Before the story, on the host: turn on Shared Crew in Settings → Developer → Feature
        previews if it is listed there, and restart Kiro Crew.
        """,
        """
        Before the story, on the teammate's machine: install the desktop app and sign it in with
        company SSO as the teammate.
        """,
    ],
    known_issues="#37376 #37385",
    also={"tier": "rc", "persona": "new-user", "placement": "desktop-client"},
)
@agentic.machines("ubuntu-24.04-desktop", "laptop-linux")
@agentic.budget(minutes=40)
@agentic.variant(
    "macos-viewer",
    change="""
        The teammate's machine is a Mac with the desktop app from the same nightly. Every
        expectation above holds.
    """,
    machines=["ubuntu-24.04-desktop", "laptop-macos"],
)
@agentic.variant(
    "teammate-made-bot",
    change="""
        The teammate creates Scoreboard from their Crew window instead of the owner, and asks it for
        the dashboard. The teammate and the owner both see its Dashboard page, and the Bot is listed
        for both of them.
    """,
    also={"tier": "manual"},
)
@agentic.variant(
    "windows-viewer",
    change="""
        The teammate's machine is Windows 11 with the desktop app. Every expectation above holds.
    """,
    machines=["ubuntu-24.04-desktop", "laptop-windows"],
    also={"tier": "manual"},
)
def test_teams_relay_bot_dashboard(tester):
    """A teammate on our Shared Crew sees the page a Bot built

    As a teammate on our team's Crew, I want to open a Bot someone made there and see its Dashboard
    page, so that when the Bot builds something for us I can see what it built, not a note that only
    its owner may look.
    """
    tester.play("""
        As the owner, on the host, open the Bots page and create a Bot named "Scoreboard", keeping
        the defaults. In its chat, send "Set up a dashboard showing what you're working on, how it's
        going, and what's next." Wait until its Dashboard tab shows a page.
    """)
    tester.play("""
        As the teammate, open your team's Crew from the Crew switcher's Shared Crews group. In its
        window, open the Bots page, open Scoreboard, then its Dashboard tab.
    """)
    tester.play("""
        As the teammate, in Scoreboard's chat, send "Add a line to your dashboard that says Teammate
        was here." Go back to the Dashboard tab and wait there, without reloading, for up to two
        minutes.
    """)
    tester.play("As the owner, on the host, open Scoreboard's Dashboard tab.")

    tester.check("""
        The teammate sees Scoreboard's Dashboard page, the same page the owner sees, and never "Only
        this bot's owner can see its dashboard."
    """)
    tester.check("""
        After the Bot changes its page, the teammate's Dashboard tab shows the new line by itself,
        without a reload.
    """)
    tester.check("""
        Every control the Dashboard tab offers the teammate works for them as it does for the owner,
        a staged page's Keep or Discard included (#38209: a teammate acts as the owner inside the
        Crew); none is offered and then fails.
    """)
    tester.check("""
        The owner's own Dashboard tab keeps updating live and is unchanged by the teammate's visit.
    """)

    tester.look_for("""
        Seconds from the Bot changing its page to the new line showing in the teammate's tab.
    """)
    tester.look_for("Whether Download as HTML is offered to the teammate, and what it does.")
    tester.look_for("""
        #37376 is fixed in this build by #37385: "Only this bot's owner can see its dashboard." on a
        Bot a person made on the Crew is a regression of that fix.
    """)
