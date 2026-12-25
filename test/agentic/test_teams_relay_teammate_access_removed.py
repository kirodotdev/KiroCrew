"""Story teams-relay-teammate-access-removed, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        """
        When step 2 says, as the admin, remove the teammate on the Crew's Users tab in the console.
        When step 6 says, add them again. Note the time of each change for the report.
        """,
    ],
    known_issues="#35144 #35167",
    also={"tier": "rc", "persona": "new-user", "placement": "desktop-client"},
)
@agentic.machines("ubuntu-24.04-desktop", "laptop-linux")
@agentic.budget(minutes=35)
@agentic.variant(
    "crew-deleted",
    change="""
        Instead of removing the teammate, the operator deletes the Shared Crew in the console while
        the teammate's window is open. On the teammate's side the window must say the Crew is no
        longer available in plain words, and the list must drop it within about a minute, with no
        message that blames the teammate. On the host, the Home page's Tunnel tile and the Remote
        Control card in Settings → Remote Crew must say the Crew this machine hosted was removed by
        its admin, not that a restart will connect it. Today the tile can read "the lease service
        refused this Crew (ResourceNotFoundException): the Crew's identity is disabled or deleted"
        and the card "Remote Control is set to on but not connected. Restart Kiro Crew to connect.";
        record both. Skip the access-restore step.
    """,
    also={"tier": "manual"},
)
def test_teams_relay_teammate_access_removed(tester):
    """My admin removes my access to our Shared Crew while its window is open, and I am told so

    As a teammate whose admin has just taken me off our team's Crew, I want the Crew's window to say
    plainly that my access ended and who can give it back, so that I do not keep working in a Crew I
    may no longer use, or wait on a reconnect that will never come.
    """
    tester.play("""
        As the teammate, open your team's Crew from the Crew switcher's Shared Crews group. In its
        window, start a chat and send "Say hello and tell me the name of the machine you are running
        on." Wait for the reply and keep the window open.
    """)
    tester.play("""
        Ask the operator to remove your access to the team's Shared Crew, as your admin would.
    """)
    tester.play("""
        Stay in the Crew's window without reloading it. Every minute for up to five minutes, send
        "Are you still there?" if the window lets you, and read what the window shows.
    """)
    tester.play("""
        In your app's main window, open the Crew switcher and look for the Crew. Then open Settings
        → Remote Crew and read the Shared Crews card. If the Crew is still listed, choose it and
        read what it says.
    """)
    tester.play("""
        As the owner, on the host, open the teammate's chat from the sessions list and read it.
    """)
    tester.play("""
        Ask the operator to give your access back. Without restarting the app or signing in again,
        wait up to three minutes, then open the Crew from the switcher and open the chat from step
        1.
    """)

    tester.check("""
        Within four minutes of the access being removed, the Crew's window stops showing the Crew
        and says in plain words that this teammate no longer has access to that Crew, by its name,
        and that their admin can give it back. It offers a way to close the window, and nothing in
        it keeps retrying.
    """)
    tester.check("""
        No message the teammate sends after the window has told them their access ended is run on
        the host. A message the window accepted before the notice shows either as sent and answered,
        or as not sent; never as sent when the host never got it.
    """)
    tester.check("""
        The window never shows a red retrying state, "Relay refused the connection — retrying" or
        "Relay session ended — reopen this Crew", for a teammate whose access was removed, and never
        blames the teammate's own set-up, sign-in or network.
    """)
    tester.check("""
        Within about a minute of the change, the switcher and the Shared Crews card no longer list
        the Crew, or list it as one the teammate cannot open, and agree with each other. Choosing a
        listed row says the teammate no longer has access, never that the Crew is offline.
    """)
    tester.check("""
        The teammate's chat stays on the host: the owner still sees it, named for the teammate, with
        every message the host accepted.
    """)
    tester.check("""
        Once the access is back, the Crew is listed online within about a minute and opens with no
        restart, no new sign-in and no settings change, and the chat from step 1 is still there.
    """)

    tester.look_for("""
        Seconds from the access change to the window's notice (the desktop app learns of it at its
        next token renewal, up to 240 s by design) and to the list changing (read about once a
        minute).
    """)
    tester.look_for("""
        Today's notice reads "You no longer have access to <Crew>." and "To get access back, ask
        your admin." with Close window only; a row refused this way reads "You no longer have access
        to this Crew."
    """)
    tester.look_for("""
        #35144 is fixed in this build by #35167: a window that keeps retrying with no notice after
        the access is gone is a regression of that fix.
    """)
    tester.look_for("""
        What the window shows between the change and the notice, and whether a message sent then got
        an answer.
    """)
