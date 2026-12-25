"""Story teams-relay-teammate-added-later, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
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
            Kiro relay as the team's Shared Crew.
        """,
        "viewer": """
            The teammate's own machine. The Kiro Crew desktop app installed, not yet signed in to
            Kiro.
        """,
        "owner_login": "the owner's Identity Center user",
        "teammate_login": """
            the teammate's Identity Center user, not yet a member of the Shared Crew
        """,
    },
    operator_steps=[
        """
        Before the story: a Shared Crew set up as https://kiro.dev/docs/crew/shared-crews/ says,
        with its host online. The teammate is not yet a member.
        """,
        "Before the story, on the teammate's machine: install the desktop app. Do not sign it in.",
        """
        Tell the teammate the Identity Center portal and its Region, as their admin would, and
        approve the sign-in code with the teammate's user. When step 3 says, as the admin, add the
        teammate on the Crew's Users tab in the console, and note the time.
        """,
    ],
    known_issues="#37522 #37523",
    also={"persona": "new-user", "placement": "desktop-client"},
)
@agentic.machines("ubuntu-24.04-desktop", "laptop-linux")
@agentic.budget(minutes=30)
@agentic.variant(
    "macos-viewer",
    change="""
        The teammate's machine is a Mac with the desktop app from the same nightly. Every
        expectation above holds; record whether the "added to" message, once it exists, also reaches
        macOS Notification Center.
    """,
    machines=["ubuntu-24.04-desktop", "laptop-macos"],
)
def test_teams_relay_teammate_added_later(tester):
    """My admin adds me to our Shared Crew while my app is open, and the app tells me

    As a teammate who has not been added to our team's Crew yet, I want my desktop app to tell me
    what is missing and, once my admin adds me, to tell me the Crew is there, so that I neither
    think I have no Crews nor miss the one I was just given.
    """
    tester.play("""
        Open the desktop app and sign in with company SSO through the portal your admin gave you.
        Approve the code.
    """)
    tester.play("""
        Open the Crew switcher in the top header and look for your team's Crew. Then open Settings →
        Remote Crew and read the Shared Crews card and the card under it. From what they say, work
        out what you need and who to ask.
    """)
    tester.play("Ask the operator, as your admin, to add you to the team's Crew.")
    tester.play("""
        Without reloading the dashboard, restarting the app or signing in again, keep the app's main
        window open for up to three minutes and watch for anything that tells you about the Crew.
        Then open the switcher again.
    """)
    tester.play("Open the Crew from whatever told you about it, or from its row.")
    tester.play("Quit the desktop app, start it again, and look for the same message.")

    tester.check("""
        Before access is given, the list says this account has no Shared Crews to open yet and that
        an admin adds people to a Crew; it does not read as if the teammate must ask for a new Crew
        to be set up, and it does not say the relay is not set up.
    """)
    tester.check("""
        Within about a minute of the access being given, the Crew is listed online in the switcher
        and on the Shared Crews card, with no reload, restart or new sign-in.
    """)
    tester.check("""
        The app tells the teammate once that they were added to the Crew, by its name, with a way to
        open it there (#37522), and does not tell them again after a restart or for a Crew they were
        already told about.
    """)
    tester.check("""
        The Crew opens in the app's main window within 10 s of choosing it, on the Crew's dashboard.
    """)

    tester.look_for("""
        Today the switcher's Shared Crews group shows only once the account has at least one Shared
        Crew, so before access is given the switcher has no group, and Settings → Remote Crew says
        "You don't have any Shared Crews to open yet." with a "Set up a new Shared Crew" card saying
        "Shared Crews are created and managed by an admin in the AWS Management Console. Ask your
        admin to set one up for your team."
    """)
    tester.look_for("""
        #37522 asks for the "added to" notice and open PR #37523 adds it; until it lands, a Crew
        that appears with no notice is the known gap, not a new finding.
    """)
    tester.look_for("""
        Seconds from the access change to the row showing (the list is read about once a minute).
    """)
