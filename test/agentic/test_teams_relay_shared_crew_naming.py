"""Story teams-relay-shared-crew-naming, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
            the app as the teammate, and the team's Crew listed online in the Crew switcher. The app
            has not shown this Crew to the teammate before.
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
    known_issues="#38133",
    also={"tier": "rc", "persona": "new-user", "placement": "desktop-client"},
)
@agentic.machines("ubuntu-24.04-desktop", "laptop-linux")
@agentic.budget(minutes=25)
def test_teams_relay_shared_crew_naming(tester):
    """Every place my app names the Crews shared with me calls them Shared Crews

    As a teammate who was given access to our team's Crew, I want every screen, note and help page
    in my app to call it by one name, Shared Crew, so that I can tell the switcher, Settings and the
    docs are all talking about the same thing.
    """
    tester.play("""
        As the teammate, in your own app's main window, open the notifications in the top bar and
        read the note about the Crew you were given access to.
    """)
    tester.play("""
        Open the Crew switcher in the top header. Read the heading of the group your team's Crew is
        in, the line under it, the words on the Crew's row (its kind and status), and the hover text
        of any mark at the end of the row.
    """)
    tester.play("""
        Open Settings → Remote Crew. Read the card that lists the Crews shared with you, and the
        card about setting up a new one.
    """)
    tester.play("""
        Open Settings → Notifications and find the channel for notes about Crews shared with you.
        Read its name and its description.
    """)
    tester.play("""
        Open the product's public help page on remote Crews (remote-crew.md in the Kiro Crew docs)
        and read its part about the Crew switcher and the Crews shared with you.
    """)
    tester.play("""
        In the app's main window, open Settings → Agent Harness → Kiro Agent → Kiro sign-in and
        choose Sign out. Open the Crew switcher again and read what it says about the Crews shared
        with you.
    """)

    tester.check("""
        Every string the teammate reads about these Crews says "Shared Crew" or "Shared Crews": the
        note, the switcher's group heading and its messages, Settings → Remote Crew, the
        notifications channel, the help page and the signed-out message. None says "Team Crew" or
        "Team Crews".
    """)
    tester.check("""
        The switcher's group and the Settings → Remote Crew card use the same name for the same
        list, and the help page uses it too, so a teammate following the note ("open it from ... in
        the Crew switcher") finds a group of that name.
    """)
    tester.check("""
        The row's kind tells a Crew shared with the teammate apart from their own (Personal) one in
        words that match the group's name.
    """)
    tester.check("""
        After Sign out, the switcher says in plain words to sign in to Kiro to see the Shared Crews,
        and shows no error.
    """)

    tester.look_for("""
        Today's copy, read in the code: the group heading and the Notifications channel read "Team
        Crews"; the note reads "You've been added to <name>" with "Open it from Team Crews in the
        Crew switcher."; the empty, signed-out, not-set-up and failure lines read "No Team Crews to
        open.", "Sign in to Kiro to see your Team Crews.", "Team Crews over the relay aren't set
        up." and "Couldn't load your Team Crews."; the row's kind reads "Team" or "Personal";
        Settings → Remote Crew's card is titled "Shared Crews"; the help page's section is headed
        "The Team Crews group". Record the words of every place, with where it was.
    """)
    tester.look_for("""
        The switcher button's accessible name while a new Crew is unread ("Switch crew, new Team
        Crew" today): read it with the accessibility inspector or a screen reader if the run has
        one.
    """)
    tester.look_for("Whether the note's Open action and the switcher row open the same Crew.")
