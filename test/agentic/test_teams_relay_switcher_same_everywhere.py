"""Story teams-relay-switcher-same-everywhere, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="idc",
    preconditions={
        "build": """
            The same 0.14.0 nightly on both machines: 0.14.0.dev20261116061021 (desktop app
            0.14.0-nightly.20261116t061021) or a later 0.14.0 nightly
        """,
        "connection": "Kiro Relay",
        "host": """
            The Shared Crew's host. Kiro Crew running, signed in to Kiro with a test identity whose
            Kiro profile can run chats, first run finished, Remote Control on and connected to the
            relay as the team's Shared Crew, Shared Crew preview on.
        """,
        "viewer": """
            The teammate's own machine. The Kiro Crew desktop app installed, signed in to Kiro in
            the app as the teammate, and the team's Crew listed online in the Crew switcher. The
            app's settings are as they install: no hidden or developer switch turned on.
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
    known_issues="#38135",
    also={"tier": "rc", "persona": "new-user", "placement": "desktop-client"},
)
@agentic.machines("ubuntu-24.04-desktop", "laptop-linux")
@agentic.budget(minutes=25)
@agentic.variant(
    "from-a-remote-crew",
    change="""
        Before the story the teammate's app also has a Remote Crew of their own over SSH: a dev box
        (remote-linux-ssh) added in Settings → Remote Crew with an SSH key the teammate's machine
        holds, connected once. At step 3 the teammate first chooses that Remote Crew from the main
        window's switcher, waits until it is on screen, and opens the switcher it shows. The group
        of Crews shared with them must still be there with the same rows and status as on Local, and
        choosing the team's Crew from it opens it as it does from Local.
    """,
    machines=["ubuntu-24.04-desktop", "laptop-linux", "remote-linux-ssh"],
    also={"tier": "manual"},
)
@agentic.variant(
    "macos-viewer",
    change="""
        The teammate's machine is a Mac with the desktop app from the same nightly. Every
        expectation above holds, and the Shared Crew does not open as a separate macOS window.
    """,
    machines=["ubuntu-24.04-desktop", "laptop-macos"],
    also={"tier": "manual"},
)
def test_teams_relay_switcher_same_everywhere(tester):
    """Our Shared Crew opens in my main window, and the Crew switcher lists the same Crews wherever
    I am

    As a teammate who moves between my own Crew and our team's Shared Crew all day, I want the
    Shared Crew to open in my app's main window like any other Crew, and the Crew switcher to list
    the same Crews whichever one is on screen, so that I never lose my way back or hunt for a
    window.
    """
    tester.play("""
        As the teammate, in your own app's main window with your Local Crew on screen, open the Crew
        switcher in the top header. Note every group and every row in it, with each row's status.
    """)
    tester.play("""
        Choose your team's Crew in the switcher's group of Crews shared with you. Note where it
        opens (in the main window below the app's top bar, or in a window of its own), how long it
        takes, and which Crew the switcher you can see now shows as the current one.
    """)
    tester.play("""
        With your team's Crew on screen, open the Crew switcher at the top of what you are looking
        at. Note every group and every row again, and compare them with step 1.
    """)
    tester.play("""
        From that switcher, choose your Local Crew. Then open the switcher again and choose your
        team's Crew once more.
    """)

    tester.check("""
        Choosing the Shared Crew opens it in the app's main window, below its top bar, within 10 s,
        the same way every other Crew in the menu opens, and the switcher then shows it as the
        current Crew.
    """)
    tester.check("""
        The switcher lists the same Crews, with the same status, whichever Crew is on screen: the
        teammate's Local Crew, their own Remote Crews, and every Crew shared with them. The Shared
        Crews never drop out of it after a switch.
    """)
    tester.check("""
        No switcher the teammate sees offers the host owner's own Crews (the host's Local or Remote
        Crews) as if they were the teammate's, and no choice in it fails or shows an error.
    """)
    tester.check("""
        Going back to Local and then to the Shared Crew again takes one choice each, needs no new
        sign-in, and never leaves a second copy of the Shared Crew open.
    """)

    tester.look_for("""
        Today the Shared Crew's row carries a mark whose hover text reads "Opens in its own window",
        and choosing it opens the Crew in a window of its own (the design of #33800); a pane in the
        main window exists behind a hidden key with no setting (#38059, #38293). Record where it
        opened.
    """)
    tester.look_for("""
        Today only the main window's top bar gets the shared Crews group: a Crew shown inside the
        app (an SSH or SSM Remote Crew) has its own switcher, which never receives the list. Record
        what the switcher at the top of the Shared Crew's window or pane lists.
    """)
    tester.look_for("Seconds from choosing the row to the Crew being usable.")
