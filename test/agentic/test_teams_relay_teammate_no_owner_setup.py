"""Story teams-relay-teammate-no-owner-setup, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
            Kiro relay as the team's Shared Crew, Shared Crew preview on.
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
    known_issues="#37516 #37517 #37519",
    also={"tier": "rc", "persona": "new-user", "placement": "desktop-client"},
)
@agentic.machines("ubuntu-24.04-desktop", "laptop-linux")
@agentic.budget(minutes=30)
@agentic.variant(
    "macos-viewer",
    change="""
        The teammate's machine is a Mac with the desktop app, the set-up where #37516 was first
        seen. Every expectation above holds.
    """,
    machines=["ubuntu-24.04-desktop", "laptop-macos"],
)
@agentic.variant(
    "host-first-run-not-finished",
    change="""
        Before the story the host's owner has not answered the Privacy screen yet, so the host's
        first run is not finished. The teammate's window still opens no first-run screen. On the
        host, the owner still gets the Privacy screen at the next load, and their choice saves.
    """,
    also={"tier": "manual"},
)
@agentic.variant(
    "owner-identity-on-viewer",
    change="""
        The viewer signs in with the owner's own Identity Center user instead of the teammate's. On
        a Shared Crew the relay treats every remote caller as a teammate, the owner's own account
        included. The window must still open no first-run screen, and after the visit the host's
        Settings → Privacy switches, telemetry included, are exactly as the owner left them at the
        host. Record how the window names the owner's account and what it says on pages only the
        owner can change.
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
@agentic.variant(
    "brand-new-crew-first-opener",
    change="""
        The Shared Crew is brand new: its host was installed, signed in and connected for this run,
        and nobody has opened its dashboard yet, so nobody has done its first-run set-up. Two
        teammates take part, A on the Linux laptop and B on the Mac, each with the desktop app set
        up and signed in as the default's teammate is. Step 1 waits until the end. A opens the Crew
        first: its first-run set-up runs once, for whoever opens the Crew first, and finishes in A's
        window (or is done for the Crew with no question asked), while any choice that is the
        owner's alone, such as the Privacy screen, is never put to A and waits for the owner. Then B
        opens the Crew, and A opens it again in a fresh window: neither sees any first-run screen,
        and both land on the Crew's dashboard as A's set-up left it. Last, the owner opens the
        dashboard on the host: they are not taken through what A already did, they get only their
        own choices (the Privacy screen) at that load, and their choice saves. Record each screen
        each person saw, in order, and who saw it.
    """,
    machines=["ubuntu-24.04-desktop", "laptop-linux", "laptop-macos"],
    also={"tier": "manual"},
)
def test_teams_relay_teammate_no_owner_setup(tester):
    """A teammate's Shared Crew window never opens the host owner's first-run screens

    As a teammate opening our team's Crew from my own desktop app, I want to land on the Crew itself
    and never on its owner's first-run setup, so that I am not stuck on a screen whose buttons only
    the owner can use, and nothing I press changes the owner's privacy choices.
    """
    tester.play("""
        As the owner, on the host, open Settings → Privacy and note how the Record metrics and Send
        anonymous usage heartbeat switches are set.
    """)
    tester.play("""
        As the teammate, open the Crew switcher in the top header and choose your team's Crew under
        Shared Crews. Read the first thing its window shows, and stay on it for 30 seconds.
    """)
    tester.play("""
        In the Crew's window, open Settings and look for anything about privacy, usage data or
        first-run setup. Change nothing the screen does not offer you.
    """)
    tester.play("""
        Close the Crew's window and open the Crew again from the switcher. Its new window starts
        with an empty browser session.
    """)
    tester.play("""
        As the owner, on the host, reload the dashboard, then open Settings → Privacy again.
    """)

    tester.check("""
        The Crew's window opens on the Crew's dashboard. It never shows the owner's first-run
        screens: no Privacy screen ("Performance metrics are on" with Keep on and Turn off), no
        import or customize step, and for a teammate no "Couldn't confirm this is your Crew, so
        first-run setup is on hold."
    """)
    tester.check("""
        Nothing in the window offers the teammate a control that would change the host's privacy or
        usage-data settings and then fails with "Your choice could not be saved, so nothing changed.
        Try again." or "Turn off could not be finished or confirmed, so some usage data may still be
        on. Try again." If an owner-only screen ever does open, it can be closed (a Close button, or
        Escape) once a save has failed.
    """)
    tester.check("The second window, with its fresh browser session, behaves the same.")
    tester.check("""
        On the host, Settings → Privacy shows the switches as noted in step 1, and the owner sees no
        first-run screen the host had already finished.
    """)

    tester.look_for("""
        #37516 is fixed in this build by #37517 (first-run screens only in the owner's tab) and
        #37519 (a way out after a failed save): any first-run screen in the teammate's window is a
        regression of that fix.
    """)
    tester.look_for("Whether a first-run screen flashes for a moment before the window settles.")
    tester.look_for("""
        What the window's Settings shows a teammate for pages only the owner can change.
    """)
