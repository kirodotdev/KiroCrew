"""Story teams-relay-open-team-crew, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
            The teammate's own machine. The Kiro Crew desktop app installed, not yet signed in to
            Kiro.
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
        "Before the story, on the teammate's machine: install the desktop app. Do not sign it in.",
        """
        Tell the teammate the Identity Center portal and its Region, as their admin would, and
        approve the teammate's sign-in code when the app shows it.
        """,
    ],
    known_issues="#37516 #37517 #37519 #37764",
    also={"tier": "rc", "persona": "new-user", "placement": "desktop-client"},
)
@agentic.machines("ubuntu-24.04-desktop", "laptop-linux")
@agentic.budget(minutes=45)
@agentic.variant(
    "macos-viewer",
    change="""
        The teammate's machine is a Mac with the desktop app from the same nightly. The Crew opens
        in the app's main window, and every expectation above holds.
    """,
    machines=["ubuntu-24.04-desktop", "laptop-macos"],
)
@agentic.variant(
    "open-from-settings",
    change="""
        The teammate opens the Crew from Settings → Remote Crew instead of the switcher. Its Shared
        Crews card lists the same Crews as the switcher, with the same status, and a row opens the
        Crew the same way; the "Set up a new Shared Crew" card says an admin creates Shared Crews in
        the AWS Management Console and links there. The card must show for a teammate who never
        turned on remote crew management; today that tab can show only "Remote crew management is
        off" until it is turned on, so record what the teammate sees.
    """,
    known_issues="#37525",
)
@agentic.variant(
    "windows-viewer",
    change="""
        The teammate's machine is Windows 11 with the desktop app (KiroCrew-Setup.exe from the same
        nightly). The Crew opens in its own window and every expectation above holds.
    """,
    machines=["ubuntu-24.04-desktop", "laptop-windows"],
    also={"tier": "manual"},
)
@agentic.variant(
    "windows-host",
    change="""
        The shared Crew runs on Windows 11 with the desktop app from the same nightly, set up as a
        Shared Crew the same way with the app's own `kirocrew` command. Settings → Remote Control on
        the host reads "on" before the story, and the teammate's steps and expectations are
        unchanged.
    """,
    machines=["windows-11", "laptop-linux"],
    also={"tier": "manual"},
)
@agentic.variant(
    "host-restarts",
    change="""
        While the teammate's Crew window is open, the owner restarts Kiro Crew on the host
        (`kirocrew restart`). The teammate's row shows reconnecting or offline, then online again;
        the open window reconnects by itself within a minute of the host being back, with no new
        sign-in and no lost chat.
    """,
    also={"tier": "manual"},
)
@agentic.variant(
    "host-identity-not-active",
    change="""
        Before the story the operator deletes the host's Crew API key in the Kiro console. On the
        host, Settings → Remote Control must say in plain words why the Crew cannot connect and who
        can fix it, not "Remote Control is set to on but not connected. Restart Kiro Crew to
        connect."; on the teammate's side the Crew shows as offline or is not listed, with no
        message that blames the teammate's own set-up.
    """,
    also={"tier": "manual"},
)
@agentic.variant(
    "macos-host",
    change="""
        The shared Crew runs on a Mac (the one-line install of the same nightly), set up as a Shared
        Crew the same way. The teammate's steps and expectations are unchanged, and the owner's
        messages are named by the Mac's own computer name.
    """,
    machines=["macos-arm64", "laptop-linux"],
    also={"tier": "manual"},
)
@agentic.variant(
    "teammate-has-no-kiro-profile",
    change="""
        The teammate signs in as a user who has access to the Shared Crew but no Kiro profile of
        their own. The Shared Crew's chats run on the host, on the host's own Kiro sign-in, so the
        missing profile must not keep the teammate out: the sign-in finishes, the switcher lists the
        Crew, and steps 3 to 6 work as written, each reply coming from the host's machine. Any line
        about the missing profile is about the teammate's own Local chats (step 7 may show one) and
        says the Shared Crew still works; it never stops the sign-in, never leaves the switcher
        asking the teammate to sign in to Kiro, and never shows on the Shared Crew's pages. Today
        the sign-in of an Identity Center account with no Kiro profile stops at "This account has no
        Kiro profile, so it can't run chats. Sign in with an account that has a Kiro subscription."
        and saves nothing, and the product's remote Crew help page says such an account can't sign
        in today (both read in this build); record where the teammate was stopped.
    """,
    preconditions={
        "teammate_login": """
            a second Identity Center test user, given access to the Shared Crew by their admin, with
            no Kiro profile of its own (no Kiro subscription assigned to it)
        """,
    },
    also={"tier": "manual"},
)
@agentic.variant(
    "remote-crews-one-list",
    change="""
        Before the story the teammate's app also has a Remote Crew of their own over SSH: a dev box
        (remote-linux-ssh) added in Settings → Remote Crew with an SSH key the teammate's machine
        holds, and connected once. After step 2, the teammate opens Settings → Remote Crew and reads
        every Crew it lists. It shows one list of the teammate's Remote Crews, the dev box and the
        team's Shared Crew together, each row marked as private (the teammate's own) or shared
        (shared with them), with its status; the team's Crew is not set apart in a second card under
        another heading. Choosing the Shared Crew's row opens it as the switcher does, and the dev
        box's row connects as before. Today the help page describes the Crews shared with the
        teammate in a Shared Crews card of their own, apart from the teammate's Remote Crews (read
        in this build); record every heading the page shows and which rows each holds.
    """,
    machines=["ubuntu-24.04-desktop", "laptop-linux", "remote-linux-ssh"],
    also={"tier": "manual"},
)
def test_teams_relay_open_team_crew(tester):
    """A teammate opens our Shared Crew from their own desktop app over the Kiro relay

    As a teammate whose admin added me to our team's Crew, I want to find it in my own Kiro Crew
    desktop app and work in it beside the Crew's owner, so that we share one Crew with no tunnel,
    SSH key, port or token to set up.
    """
    tester.play("""
        As the teammate, on your own machine, open the Kiro Crew desktop app and sign in with
        company SSO, using the Identity Center portal and Region your admin gave you. Approve the
        code in the browser.
    """)
    tester.play("""
        Open the Crew switcher in the top header. Find the Shared Crews group and read your team's
        Crew row, its name, type and status.
    """)
    tester.play("""
        Choose the row. Read the first thing the Crew's window shows, and stay on it for 30 seconds.
    """)
    tester.play("""
        In the Crew's window, start a new chat and send "Say hello and tell me the name of the
        machine you are running on."
    """)
    tester.play("""
        As the owner, on the host, open the same chat from the sessions list. Read who it says
        started it and who wrote its message. Start typing a reply, look at the teammate's window
        while you type, then send it.
    """)
    tester.play("""
        In the teammate's Crew window, send "Thanks. What did the owner just say?"
    """)
    tester.play("""
        In the teammate's own app (its main window, not the Crew's window), open a Local chat and
        send "Say hello." Read what it says.
    """)
    tester.play("""
        Close the Crew's window. Open the switcher again and choose the row. Then choose the row
        once more while its window is open.
    """)
    tester.play("""
        As the owner, on the host, open Settings → Privacy and read the Record metrics and Send
        anonymous usage heartbeat switches.
    """)

    tester.check("""
        Within a minute of signing in, the Shared Crews group lists the team's Crew by its name,
        marked as a team's Shared Crew (the product may label it Team or Shared) and online, and
        says it opens in the app's main window. Nothing asks the teammate for a token, an SSH key, a
        port or an AWS account.
    """)
    tester.check("""
        Choosing the online row opens the Crew in the app's main window, below its top bar, within
        10 s.
    """)
    tester.check("""
        The Crew opens on its own dashboard, never on the host owner's first-run screens: no Privacy
        screen ("Performance metrics are on" with Keep on and Turn off), no import or customize
        step, and no "Your choice could not be saved, so nothing changed. Try again."
    """)
    tester.check("The first reply arrives within 60 s, and it comes from the host's machine.")
    tester.check("""
        Each person is named by their own account. The owner sees the teammate as the one who
        started the chat and wrote its first message, the teammate is never shown as the Crew's
        owner, and while one person types the other's message box shows "<name> is typing…" and
        unlocks when they send.
    """)
    tester.check("""
        Reopening the Crew needs no new sign-in, and choosing the row while its window is open
        brings that window forward instead of opening a second one.
    """)
    tester.check("""
        After the visit, the host's Settings → Privacy switches are as the owner left them before
        the story.
    """)

    tester.look_for("""
        Seconds from approving the sign-in code to the Shared Crews row showing; the list is read
        again about once a minute.
    """)
    tester.look_for("""
        What the row and the window show while the Crew is opening, and how long it takes.
    """)
    tester.look_for("How the teammate is named on the owner's side (an email address or a name).")
    tester.look_for("""
        #37516 is fixed in this build by #37517 and #37519: a Privacy or other first-run screen in
        the teammate's window is a regression of that fix.
    """)
